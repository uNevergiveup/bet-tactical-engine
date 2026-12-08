"""Cuotas de referencia (Pinnacle / Betfair Exchange) vía The Odds API, en plan gratuito.

Solo lee precios. Bwin sigue siendo la única casa donde se apuesta: esto dice cuándo Bwin paga
más que la probabilidad justa del mercado afilado y si los picks tempranos ganan CLV.

Uso:
  .venv/bin/python tools/odds_api_cli.py budget
  .venv/bin/python tools/odds_api_cli.py sports --check-mapping            (gratis)
  .venv/bin/python tools/odds_api_cli.py plan --stage early|close          (sin red)
  .venv/bin/python tools/odds_api_cli.py capture --stage early|close --confirm-external [--leagues 39,140] [--max-credits N]
  .venv/bin/python tools/odds_api_cli.py rematch                           (sin red: casa capturas con fixtures)
  .venv/bin/python tools/odds_api_cli.py compare [--fixture-id ID] [--min-ev 0.02] [--format table|json]
  .venv/bin/python tools/odds_api_cli.py value-report [--min-ev 0.02] [--format table|json]

Etapas: `early` pide los partidos que empiezan entre 20 y 48 h desde ahora; `mid`, entre 2 y 20 h;
`close`, los de las próximas 2 h. Con `--fixture-ids 1,2,3` (lo que usa la consola en cada lote) pide
solo las ligas de esos partidos, en la ventana de sus horarios, y la etapa sale de cuánto falta. Cada llamada cuesta nº de mercados (h2h + totals = 2) por liga y solo cobra si hay
partidos. Topes por defecto en config/odds_api.json: 450 créditos/mes y 15/día.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bet_engine.acquisition import odds_api  # noqa: E402
from bet_engine.ledger import external_odds, store  # noqa: E402

RAW_DIR = _ROOT / "outputs" / "odds_api" / "raw"


def _z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _table(cols: list[str], rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(0 filas)"
    widths = {c: max(len(c), *(len("" if r.get(c) is None else str(r.get(c))) for r in rows)) for c in cols}
    lines = [" | ".join(c.ljust(widths[c]) for c in cols), "-+-".join("-" * widths[c] for c in cols)]
    lines += [" | ".join(("" if r.get(c) is None else str(r.get(c))).ljust(widths[c]) for c in cols) for r in rows]
    return "\n".join(lines)


def _window(db: Path, stage: str | None, now: datetime, fixture_ids: list[int] | None):
    """(stage, inicio, fin, partidos) de la captura: por etapa fija o, con `fixture_ids` (un lote de la
    consola), la ventana justa de esos partidos y la etapa según cuánto falta para el primero."""
    if fixture_ids:
        rows = external_odds.fixtures_by_id(db, fixture_ids)
        start, end = external_odds.window_for_fixtures(rows)
        first = min(external_odds._parse_utc(r["kickoff_utc"]) for r in rows)
        stage = stage or external_odds.stage_for_lead((first - now).total_seconds() / 3600)
        return stage, max(start, now), end, rows
    if not stage:
        raise ValueError("Falta --stage (o --fixture-ids)")
    start, end = external_odds.window_for_stage(now, stage)
    return stage, start, end, None


def build_plan(db: Path, cfg: dict[str, Any], stage: str | None, *, now: datetime,
               leagues: list[int] | None = None, fixture_ids: list[int] | None = None) -> dict[str, Any]:
    """Ligas a pedir en esta etapa (las del mapeo con partidos en el ledger, o las indicadas),
    ordenadas por nº de partidos, con su coste y si caben en el presupuesto. Con `fixture_ids`
    solo las ligas de esos partidos y la ventana de sus horarios."""
    stage, start, end, chosen = _window(db, stage, now, fixture_ids)
    mapping = {int(k): v for k, v in cfg["league_to_sport_key"].items()}
    cost = odds_api.credit_cost(cfg["markets"], cfg["bookmakers"])
    if chosen is not None:
        fixtures = chosen
        leagues = sorted({int(f["league_id"]) for f in chosen if f.get("league_id") is not None})
    else:
        fixtures = external_odds.fixtures_for_leagues(
            db, leagues if leagues else mapping.keys(), start_utc=start.isoformat(), end_utc=end.isoformat())
    by_league: dict[int, list[dict[str, Any]]] = {}
    for fx in fixtures:
        by_league.setdefault(int(fx["league_id"]), []).append(fx)
    wanted = leagues if leagues else sorted(by_league, key=lambda lid: -len(by_league[lid]))
    status = external_odds.budget_status(db, cfg, now=now)
    planned, spent = [], 0
    for lid in wanted:
        sport_key = mapping.get(lid)
        if not sport_key:
            planned.append({"league_id": lid, "sport_key": None, "fixtures": len(by_league.get(lid, [])),
                            "cost": 0, "action": "SIN_MAPEO"})
            continue
        ok, why = external_odds.can_spend({**status, "month_spent": status["month_spent"] + spent,
                                           "day_spent": status["day_spent"] + spent}, cost)
        planned.append({"league_id": lid, "sport_key": sport_key, "fixtures": len(by_league.get(lid, [])),
                        "cost": cost, "action": "PEDIR" if ok else f"SALTAR: {why}"})
        if ok:
            spent += cost
    for item in planned:
        item["league"] = next((f.get("league") for f in by_league.get(item["league_id"], [])), None)
        item["matches"] = [f"{f.get('home')} – {f.get('away')}" for f in by_league.get(item["league_id"], [])]
    return {"stage": stage, "window_utc": [start.isoformat(), end.isoformat()], "budget": status,
            "planned_cost": spent, "leagues": planned,
            "missing_fixture_ids": sorted(set(fixture_ids or []) - {int(f["fixture_id"]) for f in fixtures})}


def run_capture(db: Path, cfg: dict[str, Any], client: odds_api.OddsApiClient, stage: str | None, *,
                now: datetime, leagues: list[int] | None = None, max_credits: int | None = None,
                fixture_ids: list[int] | None = None) -> dict[str, Any]:
    plan = build_plan(db, cfg, stage, now=now, leagues=leagues, fixture_ids=fixture_ids)
    stage, start, end, _ = _window(db, plan["stage"], now, fixture_ids)
    captured_at = now.replace(microsecond=0).isoformat()
    tol = float(cfg.get("match_kickoff_tolerance_hours", 3.0))
    out = {"stage": stage, "captured_at_utc": captured_at, "calls": [], "credits": 0}
    for item in plan["leagues"]:
        if item["action"] != "PEDIR":
            out["calls"].append({**item, "status": item["action"]})
            continue
        if max_credits is not None and out["credits"] + item["cost"] > max_credits:
            out["calls"].append({**item, "status": "SALTAR: --max-credits"})
            continue
        resp = client.odds(item["sport_key"], markets=cfg["markets"], bookmakers=cfg["bookmakers"],
                           commence_from=_z(start), commence_to=_z(end))
        events = resp.data if isinstance(resp.data, list) else []
        charged = resp.last_cost if resp.last_cost is not None else (item["cost"] if events else 0)
        external_odds.record_call(db, endpoint="odds", sport_key=item["sport_key"], stage=stage,
                                  estimated_cost=item["cost"], last_cost=charged, used=resp.used,
                                  remaining=resp.remaining, events=len(events), now=now)
        out["credits"] += charged
        raw = RAW_DIR / now.strftime("%Y-%m-%d") / f"{now.strftime('%H%M%S')}_{stage}_{item['sport_key']}.json"
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text(json.dumps(events, ensure_ascii=False), encoding="utf-8")
        cands = external_odds.fixtures_for_leagues(
            db, [item["league_id"]], start_utc=(start - timedelta(hours=tol)).isoformat(),
            end_utc=(end + timedelta(hours=tol)).isoformat())
        lookup = {str(ev.get("id")): external_odds.match_fixture(ev, cands, tolerance_hours=tol) for ev in events}
        stored = external_odds.store_events(db, events, captured_at_utc=captured_at, stage=stage,
                                            sport_key=item["sport_key"], fixture_lookup=lookup)
        out["calls"].append({**item, "status": "OK", "events": len(events),
                             "matched": sum(1 for v in lookup.values() if v), "quotes": stored,
                             "charged": charged, "api_remaining": resp.remaining})
    return out


def rematch(db: Path, cfg: dict[str, Any]) -> dict[str, int]:
    """Asigna `fixture_id` a capturas guardadas sin casar (p. ej. antes de que phase1 trajera el partido)."""
    external_odds.init(db)
    _, rows = store.query_readonly(
        db, "SELECT DISTINCT ext_event_id, sport_key, commence_time_utc, home_team, away_team FROM external_quotes "
            "WHERE fixture_id IS NULL")
    inverse: dict[str, list[int]] = {}
    for lid, key in cfg["league_to_sport_key"].items():
        inverse.setdefault(key, []).append(int(lid))
    tol = float(cfg.get("match_kickoff_tolerance_hours", 3.0))
    matched = 0
    import sqlite3
    from contextlib import closing

    for r in rows:
        ko = datetime.fromisoformat(str(r["commence_time_utc"]).replace("Z", "+00:00"))
        cands = external_odds.fixtures_for_leagues(
            db, inverse.get(r["sport_key"], []), start_utc=(ko - timedelta(hours=tol)).isoformat(),
            end_utc=(ko + timedelta(hours=tol)).isoformat())
        fid = external_odds.match_fixture({"commence_time": r["commence_time_utc"], "home_team": r["home_team"],
                                           "away_team": r["away_team"]}, cands, tolerance_hours=tol)
        if fid:
            with closing(sqlite3.connect(str(db))) as conn:
                conn.execute("UPDATE external_quotes SET fixture_id = ? WHERE ext_event_id = ? AND fixture_id IS NULL",
                             (fid, r["ext_event_id"]))
                conn.commit()
            matched += 1
    return {"unmatched_events": len(rows), "matched_now": matched}


def _ids(raw: str | None) -> list[int] | None:
    return [int(x) for x in raw.split(",") if x.strip()] if raw else None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Cuotas de referencia (The Odds API, plan gratuito)")
    p.add_argument("--db", type=Path, default=None)
    p.add_argument("--config", type=Path, default=None)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="Un único objeto JSON en stdout (contrato de la consola)")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name: str, **kw: Any) -> argparse.ArgumentParser:
        return sub.add_parser(name, parents=[common], **kw)

    add("budget", help="Créditos gastados este mes/hoy y lo último que dijo la API")
    sp = add("sports", help="Lista competiciones (gratis) y valida el mapeo de ligas")
    sp.add_argument("--check-mapping", action="store_true")
    pl = add("plan", help="Qué ligas se pedirían y cuánto costaría (sin red)")
    pl.add_argument("--stage", choices=("early", "mid", "close"), default=None)
    pl.add_argument("--leagues", default=None, help="IDs API-Football separados por coma")
    pl.add_argument("--fixture-ids", default=None, help="Partidos de un lote (fixture_id separados por coma)")
    cp = add("capture", help="Pide cuotas de referencia y las guarda en el ledger")
    cp.add_argument("--stage", choices=("early", "mid", "close"), default=None)
    cp.add_argument("--leagues", default=None)
    cp.add_argument("--fixture-ids", default=None)
    cp.add_argument("--max-credits", type=int, default=None)
    cp.add_argument("--confirm-external", action="store_true")
    add("rematch", help="Casa con fixtures las capturas guardadas sin partido (sin red)")
    cm = add("compare", help="Bwin frente a la probabilidad justa de referencia (sin red)")
    cm.add_argument("--fixture-id", type=int, default=None)
    cm.add_argument("--min-ev", type=float, default=None, help="Solo filas con EV >= este valor")
    cm.add_argument("--format", choices=("table", "json"), default="table")
    vr = add("value-report", help="¿Gana apostar en Bwin cuando paga más que la referencia?")
    vr.add_argument("--min-ev", type=float, default=None)
    vr.add_argument("--format", choices=("table", "json"), default="table")
    return p


def json_result(args: argparse.Namespace, db: Path, cfg: dict[str, Any], *, now: datetime,
                client: odds_api.OddsApiClient | None) -> tuple[int, dict[str, Any]]:
    """Mismo trabajo que la salida de texto, como un objeto (contrato 1.0-console-contract)."""
    leagues = [int(x) for x in args.leagues.split(",") if x.strip()] if getattr(args, "leagues", None) else None
    fids = _ids(getattr(args, "fixture_ids", None))
    cmd = f"odds-{args.command}"

    def res(status: str, reason: str, data: Any, *, code: int = 0, counts: dict | None = None,
            error: str | None = None, hint: str | None = None) -> tuple[int, dict[str, Any]]:
        return code, {"command": cmd, "status": status, "reason": reason, "exit_code": code, "error": error,
                      "hint": hint, "counts": counts or {}, "paths": {}, "next_action": None, "warnings": [],
                      "data": data}

    def get_client() -> odds_api.OddsApiClient:
        return client or odds_api.OddsApiClient(api_key=odds_api.load_api_key(), base_url=cfg["base_url"])

    try:
        if args.command == "budget":
            return res("OK", "Créditos de The Odds API", external_odds.budget_status(db, cfg, now=now))
        if args.command == "sports":
            soccer = [s for s in get_client().sports().data if str(s.get("key", "")).startswith("soccer_")]
            known = {s["key"] for s in soccer}
            bad = {lid: key for lid, key in cfg["league_to_sport_key"].items() if key not in known}
            return res("OK" if not bad else "NEEDS_MANUAL", "Mapeo correcto" if not bad else "Claves de liga inexistentes",
                       {"sports": soccer, "bad_mapping": bad}, code=0 if not bad else 2,
                       counts={"soccer": len(soccer), "bad_mapping": len(bad)})
        if args.command == "plan":
            plan = build_plan(db, cfg, args.stage, now=now, leagues=leagues, fixture_ids=fids)
            return res("OK", f"Plan {plan['stage']}: {plan['planned_cost']} créditos", plan,
                       counts={"leagues": len(plan["leagues"]), "planned_cost": plan["planned_cost"]},
                       hint=None if plan["leagues"] else "Sin partidos de ligas mapeadas: corre phase1 o indica ligas")
        if args.command == "capture":
            if not args.confirm_external:
                return res("NEEDS_MANUAL", "capture llama a The Odds API: falta --confirm-external", None, code=2)
            out = run_capture(db, cfg, get_client(), args.stage, now=now, leagues=leagues, max_credits=args.max_credits,
                              fixture_ids=fids)
            return res("OK", f"Captura {out['stage']}: {out['credits']} créditos", out,
                       counts={"credits": out["credits"],
                               "events": sum(c.get("events", 0) for c in out["calls"]),
                               "matched": sum(c.get("matched", 0) for c in out["calls"])})
        if args.command == "rematch":
            out = rematch(db, cfg)
            return res("OK", f"{out['matched_now']} partidos casados", out, counts=out)
        if args.command == "compare":
            rows = external_odds.compare(db, cfg, [args.fixture_id] if args.fixture_id else None)
            if args.min_ev is not None:
                rows = [r for r in rows if r["ev"] >= args.min_ev]
            rows.sort(key=lambda r: -r["ev"])
            names = {}
            ids = sorted({r["fixture_id"] for r in rows})
            if ids:
                _, fx = store.query_readonly(db, f"SELECT fixture_id, home, away, league, kickoff_utc FROM fixtures "
                                                 f"WHERE fixture_id IN ({','.join('?' for _ in ids)})", tuple(ids))
                names = {f["fixture_id"]: f for f in fx}
            for r in rows:
                f = names.get(r["fixture_id"], {})
                r.update({"home": f.get("home"), "away": f.get("away"), "league": f.get("league"),
                          "kickoff_utc": f.get("kickoff_utc")})
            return res("OK", f"{len(rows)} cuotas comparadas", {"rows": rows}, counts={"rows": len(rows)})
        if args.command == "value-report":
            rep = external_odds.value_report(db, cfg, threshold=args.min_ev)
            return res("OK", f"Estado {rep['gate']}", rep, counts={"candidates": rep["candidates"], "settled": rep["settled"]})
    except odds_api.OddsApiError as exc:
        return res("ERROR", "Fallo de The Odds API", None, code=1, error=str(exc))
    except ValueError as exc:
        return res("ERROR", "Parámetros inválidos", None, code=1, error=str(exc))
    return res("ERROR", "Comando desconocido", None, code=1)


def main(argv: list[str] | None = None, *, client: odds_api.OddsApiClient | None = None,
         now: datetime | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "json", False):
        db = args.db if args.db is not None else store.default_db_path()
        code, obj = json_result(args, db, odds_api.load_config(args.config), now=now or datetime.now(timezone.utc),
                                client=client)
        print(json.dumps(obj, ensure_ascii=False, default=str))
        return code
    db = args.db if args.db is not None else store.default_db_path()
    cfg = odds_api.load_config(args.config)
    now = now or datetime.now(timezone.utc)
    leagues = [int(x) for x in args.leagues.split(",") if x.strip()] if getattr(args, "leagues", None) else None
    fids = _ids(getattr(args, "fixture_ids", None))

    def get_client() -> odds_api.OddsApiClient:
        return client or odds_api.OddsApiClient(api_key=odds_api.load_api_key(), base_url=cfg["base_url"])

    if args.command == "budget":
        print(json.dumps(external_odds.budget_status(db, cfg, now=now), ensure_ascii=False, indent=2))
        return 0
    if args.command == "sports":
        try:
            resp = get_client().sports()
        except odds_api.OddsApiError as exc:
            print(f"✗ {exc}")
            return 1
        soccer = [s for s in resp.data if str(s.get("key", "")).startswith("soccer_")]
        if not args.check_mapping:
            print(_table(["key", "title", "active"], soccer))
            return 0
        known = {s["key"] for s in soccer}
        bad = {lid: key for lid, key in cfg["league_to_sport_key"].items() if key not in known}
        print(f"Competiciones de fútbol en The Odds API: {len(known)}")
        print("Mapeo correcto." if not bad else "Claves que no existen (corrige config/odds_api.json):")
        for lid, key in bad.items():
            print(f"  liga {lid}: {key}")
        return 0 if not bad else 1
    if args.command == "plan":
        plan = build_plan(db, cfg, args.stage, now=now, leagues=leagues, fixture_ids=fids)
        b = plan["budget"]
        print(f"Etapa {plan['stage']} · partidos entre {plan['window_utc'][0]} y {plan['window_utc'][1]}")
        print(f"Créditos: mes {b['month_spent']}/{b['month_cap']} · hoy {b['day_spent']}/{b['day_cap']} · "
              f"la API dijo que quedan {b['api_remaining']}")
        print(_table(["league_id", "sport_key", "fixtures", "cost", "action"], plan["leagues"]))
        if not plan["leagues"]:
            print("Ningún partido de ligas mapeadas en el ledger para esa ventana: corre antes phase1 del día "
                  "(o tools/horizon_scan.py para D+1) o indica --leagues 39,140,...")
        print(f"\nCoste previsto: {plan['planned_cost']} créditos (solo cobra si la liga tiene partidos)")
        return 0
    if args.command == "capture":
        if not args.confirm_external:
            raise SystemExit("capture llama a The Odds API: exige --confirm-external")
        try:
            out = run_capture(db, cfg, get_client(), args.stage, now=now, leagues=leagues,
                              max_credits=args.max_credits, fixture_ids=fids)
        except odds_api.OddsApiError as exc:
            print(f"✗ {exc}")
            return 1
        print(_table(["league_id", "sport_key", "status", "events", "matched", "quotes", "charged", "api_remaining"],
                     out["calls"]))
        print(f"\nCréditos gastados: {out['credits']}")
        return 0
    if args.command == "rematch":
        print(json.dumps(rematch(db, cfg), ensure_ascii=False))
        return 0
    if args.command == "compare":
        rows = external_odds.compare(db, cfg, [args.fixture_id] if args.fixture_id else None)
        if args.min_ev is not None:
            rows = [r for r in rows if r["ev"] >= args.min_ev]
        rows.sort(key=lambda r: (r["fixture_id"], r["canonical_key"], r["bwin_captured_at_utc"]))
        if args.format == "json":
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            print(_table(["fixture_id", "canonical_key", "bwin_odd", "fair_odd", "ev", "hours_to_kickoff",
                          "ref_bookmaker", "gap_hours", "ev_vs_close"], rows))
        return 0
    if args.command == "value-report":
        rep = external_odds.value_report(db, cfg, threshold=args.min_ev)
        if args.format == "json":
            print(json.dumps(rep, ensure_ascii=False, indent=2))
            return 0
        print(f"Bwin por encima de la referencia (EV >= {rep['threshold']:.0%}): {rep['candidates']} selecciones "
              f"de {rep['fixtures']} partidos")
        print(f"Liquidadas: {rep['settled']} · acierto {rep['hit_rate']} · cuota media {rep['avg_odd']} · "
              f"EV esperado {rep['ev_expected']} · ROI plano {rep['roi_flat']}")
        print(f"CLV frente al cierre de referencia: medio {rep['clv_mean']} · positivos {rep['clv_positive_pct']} % "
              f"(n={rep['clv_n']})")
        print(f"Estado: {rep['gate']} (≥ 50 liquidadas con ROI y CLV > 0 para fiarse; pasar a plan de pago lo decides tú)")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
