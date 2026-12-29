"""Backtest y ajuste fuera de muestra de los props de jugador (2026-12-07).

Para cada titular de un partido terminado de la caché de API-Football predice P(estadística ≥ umbral)
con `evaluate_player_prop_quant` (la misma función que producción) usando solo sus partidos
anteriores de la misma liga, temporada y equipo, y lo compara con lo que pasó. Sin red.

Ajusta en la primera mitad temporal (por fecha) y mide en la segunda:
  1. priors por posición = tasa por 90' de los titulares de la liga (mitad de ajuste);
  2. minutos de encogimiento hacia el prior, por familia;
  3. ajuste por rival (`hour_batch_players.opponent_factor_from_rows`): k partidos y exponente.
Escribe `config/player_props.json` solo con lo que mejora la log-loss fuera de muestra frente a la
versión anterior (nulos como dato ausente, priors a mano, 180 min, sin rival).

Uso: .venv/bin/python tools/evaluate_player_props.py [--write]

`--duel` (2026-12-09): solo el factor de duelo de banda de las faltas y tarjetas del lateral (atacante
del carril rival según el XI de cada partido, faltas que provoca frente a su posición). Con `--write`
añade la sección `duel` al config solo para las familias que mejoran la log-loss de prueba.
`--cache DIR` lee otra carpeta de `fixtures` de la caché (por defecto la del repositorio).
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bet_engine.context.hour_batch_players import (  # noqa: E402
    METRICS, OPPONENT_METRIC, missing_blocked_shots, opponent_factor_from_rows, stat_value,
)
from bet_engine.markets import staking_and_policy as sp  # noqa: E402

CACHE = ROOT / "outputs" / ".api_football_history_cache" / "fixtures"
OUT_DIR = ROOT / "audit" / "iteracion_2_6_props"
CONFIG = ROOT / "config" / "player_props.json"
THRESHOLDS = {"PLAYER_SHOTS": (1, 2, 3), "PLAYER_ON_TARGET": (1, 2), "PLAYER_FOULS_COMMITTED": (1, 2, 3),
              "PLAYER_SCORER": (1, 2), "PLAYER_CARDS": (1,), "PLAYER_ASSISTS": (1,), "PLAYER_GOAL_OR_ASSIST": (1,),
              "PLAYER_TACKLES": (1, 2, 3, 4), "PLAYER_OFFSIDES": (1, 2)}
TEAM_STAT = {"Total Shots": "shots", "Shots on Goal": "on_target", "Fouls": "fouls", "Yellow Cards": "yellow",
             "Blocked Shots": "blocked"}
SHRINK_GRID = (180.0, 360.0, 540.0, 900.0, 1350.0)
OPP_GRID = ((10.0, 0.5), (10.0, 1.0), (5.0, 1.0), (20.0, 1.0))
SCALE_GRID = (0.8, 0.85, 0.9, 0.95, 1.05, 1.1, 1.15, 1.2)


def _num(v):
    if isinstance(v, str) and v.endswith("%"):
        return None
    return float(v) if isinstance(v, (int, float)) else (0.0 if v is None else None)


def load_fixtures():
    best = {}
    for path in glob.glob(str(CACHE / "*.json")):
        try:
            doc = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        fetched = str(doc.get("fetched_at_utc") or "")
        for fx in doc.get("response") or []:
            if not isinstance(fx, dict) or not fx.get("players"):
                continue
            fixture = fx.get("fixture") or {}
            league = fx.get("league") or {}
            if (fixture.get("status") or {}).get("short") != "FT" or "friendl" in str(league.get("name", "")).lower():
                continue
            fid = fixture.get("id")
            if fid not in best or fetched > best[fid][0]:
                best[fid] = (fetched, fx)
    return [fx for _, fx in best.values()]


def team_rows(fx):
    """{team_id: {"own": {...}, "conceded": {...}}} con la estadística de equipo de la API."""
    own = {}
    for block in fx.get("statistics") or []:
        tid = (block.get("team") or {}).get("id")
        vals = {TEAM_STAT[s["type"]]: _num(s.get("value")) for s in block.get("statistics") or [] if s.get("type") in TEAM_STAT}
        own[tid] = vals
    teams = fx.get("teams") or {}
    goals = fx.get("goals") or {}
    ids = [(teams.get(s) or {}).get("id") for s in ("home", "away")]
    for side, tid in zip(("home", "away"), ids):
        own.setdefault(tid, {})["goals"] = goals.get(side)
    return {tid: {"own": own.get(tid, {}), "conceded": own.get(ids[1] if tid == ids[0] else ids[0], {})} for tid in ids}


def blocked_factor(fixtures, before=None):
    """Remates de equipo / remates que la API reparte entre jugadores, en los partidos donde faltan los
    bloqueados (2026-12-29). Compensa la tasa del jugador en esos partidos."""
    total = counted = 0
    for fx in fixtures:
        if before and datetime.fromisoformat(fx["fixture"]["date"].replace("Z", "+00:00")) >= before:
            continue
        for tid, row in team_rows(fx).items():
            missing, shots = missing_blocked_shots(fx, tid), row["own"].get("shots")
            if missing and shots and missing < shots:
                total += shots
                counted += shots - missing
    return round(total / counted, 4) if counted else 1.0


def build_events(fixtures, shots_factor=1.0):
    """Apariciones por (liga, temporada, equipo) con valores nuevos (nulo = 0) y antiguos (nulo = sin dato)."""
    apps = defaultdict(list)       # (lg, season, team) -> [(kickoff, fid, pid, row)]
    team_hist = defaultdict(list)  # (lg, season, team) -> [(kickoff, rows)]
    for fx in fixtures:
        league = fx["league"]
        kickoff = datetime.fromisoformat(fx["fixture"]["date"].replace("Z", "+00:00"))
        rows = team_rows(fx)
        teams = fx.get("teams") or {}
        ids = [(teams.get(s) or {}).get("id") for s in ("home", "away")]
        for tid in ids:
            team_hist[(league["id"], league["season"], tid)].append((kickoff, rows.get(tid)))
        for block in fx["players"]:
            tid = (block.get("team") or {}).get("id")
            opp = ids[1] if tid == ids[0] else ids[0]
            missing = missing_blocked_shots(fx, tid)
            for p in block.get("players") or []:
                stats = (p.get("statistics") or [{}])[0]
                games = stats.get("games") or {}
                minutes = games.get("minutes")
                pid = (p.get("player") or {}).get("id")
                if not isinstance(minutes, int) or minutes <= 0 or not pid:
                    continue
                new, old = {}, {}
                for fam, (_, fields) in METRICS.items():
                    vals = [stat_value(stats, b, k) for b, k in fields]
                    new[fam] = sum(vals) if all(v is not None for v in vals) else None
                    raw = [stats.get(b) if k is None else (stats.get(b) or {}).get(k) for b, k in fields]
                    old[fam] = sum(raw) if all(isinstance(v, (int, float)) for v in raw) else None
                if missing != 0 and new["PLAYER_SHOTS"] is not None:
                    new["PLAYER_SHOTS"] *= shots_factor
                apps[(league["id"], league["season"], tid)].append((kickoff, fx["fixture"]["id"], pid, {
                    "fid": fx["fixture"]["id"], "pid": pid, "tid": tid, "stats": stats,
                    "minutes": minutes, "role": "SUBSTITUTE" if games.get("substitute") else "STARTER",
                    "position": games.get("position"), "kickoff_utc": kickoff.isoformat(), "new": new, "old": old,
                    # Solo se puede puntuar un prop de remates si la API contó también los bloqueados.
                    "shots_complete": missing == 0 and bool((rows.get(tid) or {}).get("own", {}).get("blocked")),
                    "opp": opp}))
    return apps, team_hist


def cases(apps, team_hist):
    """Cada titular con ≥ 4 partidos previos: (kickoff, familia, umbral, muestra previa, resultado, contexto rival)."""
    out = []
    for key, rows in apps.items():
        lg, season, _ = key
        rows.sort(key=lambda r: r[0])
        by_player = defaultdict(list)
        for kickoff, fid, pid, row in rows:
            prev = by_player[pid]
            if row["role"] == "STARTER" and len(prev) >= 4:
                opp_hist = [r for k, r in team_hist.get((lg, season, row["opp"]), []) if k < kickoff and r]
                own_hist = [r for k, r in team_hist.get(key, []) if k < kickoff and r]
                for fam, ths in THRESHOLDS.items():
                    actual = row["new"][fam]
                    if actual is None:
                        continue
                    for th in ths:
                        out.append((kickoff, fam, th, list(prev), int(actual >= th), opp_hist, own_hist, row))
            prev.append(row)
    out.sort(key=lambda c: c[0])
    return out


def evidence(prev, fam, th, mode):
    sample, missing = [], 0
    for r in prev:
        v = r[mode][fam]
        if v is None:
            missing += 1
            continue
        sample.append({"role": r["role"], "minutes": r["minutes"], "value": v, "position": r["position"],
                       "kickoff_utc": r["kickoff_utc"]})
    return {"sample": sample, "threshold_at_least": th, "n_valid": len(sample),
            "n_missing_metric_in_observed_appearances": missing}


def opp_factor(case, fam, spec):
    if not spec:
        return 1.0
    metric = OPPONENT_METRIC.get(fam)
    if not metric:  # entradas / fuera de juego: sin estadística de equipo del rival en la API
        return 1.0
    _, _, _, _, _, opp_hist, own_hist = case[:7]
    conceded = [(r.get("conceded") or {}).get(metric) for r in opp_hist]
    league = [(r.get(k) or {}).get(metric) for r in opp_hist + own_hist for k in ("own", "conceded")]
    return opponent_factor_from_rows(conceded, league, spec[0], spec[1])


def predict(case, mode, params, opp_spec=None, extra_factor=1.0):
    _, fam, th, prev, _, _, _ = case[:7]
    sp.PLAYER_PROPS_OVERRIDE = params
    res = sp.evaluate_player_prop_quant(evidence(prev, fam, th, mode), odd=2.0, market_family=fam,
                                        opponent_factor=opp_factor(case, fam, opp_spec) * extra_factor)
    return res.get("p_model")


def score(pairs):
    pairs = [(p, y) for p, y in pairs if p is not None]
    if not pairs:
        return {"n": 0}
    ll = -sum(y * math.log(max(p, 1e-6)) + (1 - y) * math.log(max(1 - p, 1e-6)) for p, y in pairs) / len(pairs)
    br = sum((p - y) ** 2 for p, y in pairs) / len(pairs)
    return {"n": len(pairs), "logloss": round(ll, 5), "brier": round(br, 5),
            "mean_p": round(sum(p for p, _ in pairs) / len(pairs), 4), "mean_y": round(sum(y for _, y in pairs) / len(pairs), 4)}


def fit_priors(train):
    """Tasa por 90' de los titulares por familia y posición en la mitad de ajuste (nulo = 0)."""
    acc = defaultdict(lambda: [0.0, 0.0])
    seen = set()
    for case in train:
        _, fam, th, prev, _, _, _ = case[:7]
        for r in prev:
            key = (fam, r["kickoff_utc"], id(r))
            if key in seen or r["role"] != "STARTER" or r["new"][fam] is None:
                continue
            seen.add(key)
            pos = str(r["position"] or "")[:1].upper() or "DEFAULT"
            for p in (pos, "DEFAULT"):
                acc[(fam, p)][0] += r["new"][fam]
                acc[(fam, p)][1] += r["minutes"]
    out = defaultdict(dict)
    for (fam, pos), (ev, mins) in acc.items():
        if mins >= 900:
            out[fam][pos] = round(ev / mins * 90.0, 4)
    return dict(out)


# --- Duelos de banda (2026-12-09, post-mortem Betis–Como) -------------------------------------------
# ¿Mejora fuera de muestra las faltas y tarjetas de un lateral saber cuántas faltas provoca el atacante
# que pisa su carril? El atacante sale del XI de ese partido (`grid` + formación, `wing_duels`) y su tasa
# de faltas recibidas, de sus partidos anteriores en cualquier competición, encogida hacia su posición.
DUEL_FAMILIES = ("PLAYER_FOULS_COMMITTED", "PLAYER_CARDS")
DUEL_BETA_GRID = (0.25, 0.5, 0.75, 1.0, 1.25)


def duel_pairs(fixtures):
    """{(fixture_id, defender_id): attacker_id} con el XI de cada partido (solo carril, sin rol dudoso)."""
    from bet_engine.context.wing_duels import OPPOSITE, _attackers, _wide_defender, lane_of

    out = {}
    for fx in fixtures:
        lineups = fx.get("lineups") or []
        if len(lineups) != 2:
            continue
        fid = fx["fixture"]["id"]
        teams = []
        for lu in lineups:
            tid = (lu.get("team") or {}).get("id")
            players = []
            for st in lu.get("startXI") or []:
                info = (st or {}).get("player") or {}
                players.append({"player_id": info.get("id"), "side": tid,
                                "_lane": lane_of(info.get("grid"), lu.get("formation"))})
            teams.append(players)
        for mine, theirs in ((teams[0], teams[1]), (teams[1], teams[0])):
            for lane in ("L", "R"):
                defender = _wide_defender(mine, lane)
                attackers = _attackers(theirs, OPPOSITE[lane], {}) if defender else []
                if defender and attackers:
                    out[(fid, defender["player_id"])] = attackers[0][0]["player_id"]
    return out


def player_timelines(apps):
    """{player_id: [(kickoff, minutes, faltas recibidas, posición)]} en todas las competiciones."""
    out = defaultdict(list)
    for rows in apps.values():
        for kickoff, _, pid, row in rows:
            drawn = stat_value(row["stats"], "fouls", "drawn")
            if drawn is not None:
                out[pid].append((kickoff, row["minutes"], drawn, str(row["position"] or "")[:1].upper() or "DEFAULT"))
    for rows in out.values():
        rows.sort(key=lambda r: r[0])
    return out


def drawn_priors(timelines, before):
    acc = defaultdict(lambda: [0.0, 0.0])
    for rows in timelines.values():
        for kickoff, mins, drawn, pos in rows:
            if kickoff < before and mins >= 45:
                for key in (pos, "DEFAULT"):
                    acc[key][0] += drawn
                    acc[key][1] += mins
    return {k: round(ev / mins * 90.0, 4) for k, (ev, mins) in acc.items() if mins >= 900}


def attacker_ratio(timelines, pid, kickoff, priors, shrink):
    rows = [r for r in timelines.get(pid, []) if r[0] < kickoff]
    if not rows:
        return None
    pos = max(set(r[3] for r in rows), key=[r[3] for r in rows].count)
    prior = priors.get(pos) or priors.get("DEFAULT")
    if not prior:
        return None
    mins = sum(r[1] for r in rows)
    drawn = sum(r[2] for r in rows)
    return ((drawn + prior * shrink / 90.0) / (mins + shrink) * 90.0) / prior


def run_duel(args, fixtures, apps, allc, cut):
    from bet_engine.context.wing_duels import FACTOR_BOUNDS, SHRINK_MINUTES

    base = json.loads(CONFIG.read_text(encoding="utf-8")) if CONFIG.exists() else {"families": {}}
    pairs = duel_pairs(fixtures)
    timelines = player_timelines(apps)
    priors = drawn_priors(timelines, cut)
    report = {"cut_utc": cut.isoformat(), "pairs": len(pairs), "priors_fouls_drawn": priors, "families": {}}
    duel_cfg = {"families": {}, "priors": {"fouls_drawn": priors}, "shrink_minutes": SHRINK_MINUTES}
    for fam in DUEL_FAMILIES:
        opp = (base.get("opponent") or {}).get(fam)
        opp_spec = (opp["k_matches"], opp["beta"]) if opp else None
        chosen = []
        for case in allc:
            row = case[7]
            if case[1] != fam or str(row.get("position") or "")[:1].upper() != "D":
                continue
            attacker = pairs.get((row["fid"], row["pid"]))
            ratio = attacker_ratio(timelines, attacker, case[0], priors, SHRINK_MINUTES) if attacker else None
            if ratio:
                chosen.append((case, ratio))
        tr = [c for c in chosen if c[0][0] < cut]
        te = [c for c in chosen if c[0][0] >= cut]

        def sc(items, beta):
            low, high = FACTOR_BOUNDS
            return score((predict(c, "new", base, opp_spec, max(low, min(high, r ** beta)) if beta else 1.0), c[4])
                         for c, r in items)

        base_tr = sc(tr, 0.0)
        best_beta, best_ll = 0.0, base_tr.get("logloss")
        for beta in DUEL_BETA_GRID:
            s = sc(tr, beta)
            if best_ll is not None and s.get("logloss") is not None and s["logloss"] < best_ll - 1e-5:
                best_beta, best_ll = beta, s["logloss"]
        test_base, test_fit = sc(te, 0.0), sc(te, best_beta)
        report["families"][fam] = {"n_train": len(tr), "n_test": len(te), "beta": best_beta,
                                   "train_base": base_tr, "test_sin_duelo": test_base, "test_con_duelo": test_fit}
        print(f"{fam:<24} duelos {len(chosen)} · beta {best_beta} · prueba sin duelo {test_base.get('logloss')} "
              f"· con duelo {test_fit.get('logloss')} (n={test_fit.get('n')})")
        if best_beta and test_fit.get("logloss") is not None and test_fit["logloss"] < test_base["logloss"]:
            duel_cfg["families"][fam] = {"beta": best_beta, "test_logloss": test_fit["logloss"],
                                         "test_logloss_sin_duelo": test_base["logloss"], "n_test": len(te)}
    sp.PLAYER_PROPS_OVERRIDE = None
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "BACKTEST_DUELOS.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.write:
        base["duel"] = {**duel_cfg, "cut_utc": cut.isoformat(), "source": "tools/evaluate_player_props.py --duel"}
        CONFIG.write_text(json.dumps(base, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"escrito {CONFIG} (duel: {sorted(duel_cfg['families']) or 'sin familias que mejoren'})")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--families", nargs="*", help="solo estas familias; con --write se fusionan en el config "
                    "existente sin tocar las demás")
    ap.add_argument("--cache", type=Path, help="carpeta `fixtures` de la caché de API-Football")
    ap.add_argument("--config", type=Path, help="config/player_props.json a leer y escribir")
    ap.add_argument("--duel", action="store_true", help="solo el factor de duelo de banda (faltas y tarjetas "
                    "del lateral); con --write añade `duel` al config sin tocar lo demás")
    ap.add_argument("--report", type=Path, help="ruta del informe (por defecto audit/iteracion_2_6_props/)")
    args = ap.parse_args()
    global CACHE, CONFIG
    if args.cache:
        CACHE = args.cache
    if args.config:
        CONFIG = args.config
    fixtures = load_fixtures()
    dates = sorted(fx["fixture"]["date"] for fx in fixtures)
    factor = blocked_factor(fixtures, datetime.fromisoformat(dates[len(dates) // 2].replace("Z", "+00:00")))
    apps, team_hist = build_events(fixtures, factor)
    allc = cases(apps, team_hist)
    cut = allc[len(allc) // 2][0]
    train = [c for c in allc if c[0] < cut]
    test = [c for c in allc if c[0] >= cut]
    print(f"partidos {len(fixtures)} · casos {len(allc)} · corte {cut.isoformat()} · ajuste {len(train)} · prueba {len(test)}")
    if args.duel:
        return run_duel(args, fixtures, apps, allc, cut)
    priors = fit_priors(train)
    report = {"generated_from": "tools/evaluate_player_props.py", "cut_utc": cut.isoformat(),
              "n_fixtures": len(fixtures), "families": {}}
    config = {"families": {}}
    for fam in (args.families or THRESHOLDS):
        tr = [c for c in train if c[1] == fam]
        te = [c for c in test if c[1] == fam]
        if fam == "PLAYER_SHOTS":
            tr, te = ([c for c in part if c[7]["shots_complete"]] for part in (tr, te))
        base_params = {}
        p_old = [predict(c, "old", base_params) for c in te]
        p_null0 = [predict(c, "new", base_params) for c in te]
        best_k, best_ll = None, None
        for k in SHRINK_GRID:
            params = {"families": {fam: {"priors": priors.get(fam), "shrink_minutes": k}}}
            s = score((predict(c, "new", params), c[4]) for c in tr)
            if best_ll is None or s["logloss"] < best_ll:
                best_k, best_ll = k, s["logloss"]
        params = {"families": {fam: {"priors": priors.get(fam), "shrink_minutes": best_k}}}
        best_opp, best_opp_ll = None, best_ll
        for spec in OPP_GRID:
            s = score((predict(c, "new", params, spec), c[4]) for c in tr)
            if s["logloss"] < best_opp_ll - 1e-5:
                best_opp, best_opp_ll = spec, s["logloss"]
        # Escala de nivel por familia (la tasa encogida no recoge del todo los minutos ni el reparto).
        best_scale, best_scale_ll = 1.0, best_opp_ll
        for scale in SCALE_GRID:
            trial = {"families": {fam: {**params["families"][fam], "rate_scale": scale}}}
            s = score((predict(c, "new", trial, best_opp), c[4]) for c in tr)
            if s["logloss"] < best_scale_ll - 1e-5:
                best_scale, best_scale_ll = scale, s["logloss"]
        params = {"families": {fam: {**params["families"][fam], "rate_scale": best_scale}}}
        p_fit = [predict(c, "new", params, best_opp) for c in te]
        p_noopp = [predict(c, "new", params) for c in te]  # con escala, sin rival
        # Misma muestra para todas: la versión anterior se queda sin número cuando los nulos le
        # vacían la muestra, y compararla en otro conjunto no diría nada.
        common = [i for i in range(len(te)) if None not in (p_old[i], p_null0[i], p_fit[i], p_noopp[i])]
        ys = [te[i][4] for i in common]
        old, null0, fitted, no_opp = (score(zip([ps[i] for i in common], ys)) for ps in (p_old, p_null0, p_fit, p_noopp))
        fitted["n_sin_numero_anterior"] = sum(1 for i in range(len(te)) if p_old[i] is None and p_fit[i] is not None)
        fam_doc = {"anterior": old, "nulos_como_cero": null0, "ajustado_sin_rival": no_opp, "ajustado": fitted,
                   "shrink_minutes": best_k, "opponent": best_opp, "rate_scale": best_scale, "priors": priors.get(fam)}
        report["families"][fam] = fam_doc
        print(f"{fam:<24} anterior {old.get('logloss')} ({old.get('mean_p')} vs {old.get('mean_y')}) · nulos=0 "
              f"{null0.get('logloss')} · ajustado {no_opp.get('logloss')} · +rival {fitted.get('logloss')} "
              f"({fitted.get('mean_p')} vs {fitted.get('mean_y')}) · K={best_k} rival={best_opp} escala={best_scale}")
        if fitted.get("logloss") is not None and fitted["logloss"] < old["logloss"]:
            entry = {"priors": priors.get(fam), "shrink_minutes": best_k, "rate_scale": best_scale}
            use_opp = best_opp and fitted["logloss"] < no_opp["logloss"]
            if not use_opp:
                fam_doc["ajustado"] = no_opp
            if fam == "PLAYER_SHOTS":
                entry["blocked_factor"] = factor
            entry["test_logloss"] = fam_doc["ajustado"]["logloss"]
            entry["test_logloss_anterior"] = old["logloss"]
            config["families"][fam] = entry
            if use_opp:
                config.setdefault("opponent", {})[fam] = {"k_matches": best_opp[0], "beta": best_opp[1]}
    sp.PLAYER_PROPS_OVERRIDE = None
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = args.report or (OUT_DIR / "BACKTEST_PROPS.json")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.families:
        merged = json.loads(CONFIG.read_text(encoding="utf-8")) if CONFIG.exists() else {"families": {}}
        for fam in args.families:
            merged.setdefault("families", {}).pop(fam, None)
            (merged.get("opponent") or {}).pop(fam, None)
        # El corte global describe a las familias ya escritas; las nuevas llevan el suyo.
        for entry in config["families"].values():
            entry["cut_utc"] = cut.isoformat()
        merged["families"].update(config["families"])
        for fam, spec in (config.get("opponent") or {}).items():
            merged.setdefault("opponent", {})[fam] = spec
        config = merged
    else:
        config.update({"cut_utc": cut.isoformat()})
    config.update({"source": "tools/evaluate_player_props.py",
                   "note": "nulos de API-Football = 0; priors de titulares por posición; encogimiento y rival fuera de muestra"})
    if args.write:
        CONFIG.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"escrito {CONFIG}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
