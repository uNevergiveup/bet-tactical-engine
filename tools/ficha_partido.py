"""Genera la ficha profunda de UN partido de una corrida (sin capturas Bwin ni paquete).

Sirve para probar o revisar la ficha antes del lote:

    .venv/bin/python tools/ficha_partido.py --eval-dir "$RUN" --fixture-id 1651629 --confirm-external

Escribe `ficha_partido.md` y `ficha_partido.json` en `--output-dir` (por defecto
`<RUN>/fichas/<FID>/`). Sin `--confirm-external` solo usa la caché de API-Football.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bet_engine.acquisition.deep_api import api_client  # noqa: E402
from bet_engine.context.match_dossier import build_dossier, collect_inputs, render_markdown  # noqa: E402


def _prop_options(args) -> list[dict]:
    if not args.packet:
        return []
    lote = args.packet.expanduser().resolve() / "lote.json"
    if not lote.is_file():
        print(f"AVISO: sin {lote}; la ficha sale sin el reparto de props por bajas.", file=sys.stderr)
        return []
    row = next((r for r in json.loads(lote.read_text(encoding="utf-8")).get("fixtures") or []
                if r.get("fixture_id") == args.fixture_id), {})
    return row.get("priced_and_linked_options") or []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--eval-dir", type=Path, required=True)
    parser.add_argument("--fixture-id", type=int, required=True)
    parser.add_argument("--confirm-external", action="store_true", help="Autoriza llamadas a API-Football")
    parser.add_argument("--max-api-calls", type=int, default=12)
    parser.add_argument("--history", type=int, default=20)
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--packet", type=Path, default=None,
                        help="Paquete del lote (lote.json): añade los props con y sin cada baja habitual")
    args = parser.parse_args(argv)

    run = args.eval_dir.expanduser().resolve()
    pre = json.loads((run / "prospective_trial/enriched/preselection.json").read_text(encoding="utf-8"))
    match = next((m for m in pre.get("matches") or [] if m.get("fixture_id") == args.fixture_id), None)
    if match is None:
        print(f"FIXTURE_NOT_IN_PRESELECTION: {args.fixture_id}", file=sys.stderr)
        return 2
    kickoff = datetime.fromisoformat(match["kickoff_madrid"]).astimezone(timezone.utc)
    target = {"fixture_id": args.fixture_id, "kickoff_utc": kickoff.isoformat(), "home": match.get("home"),
              "away": match.get("away"), "home_id": match.get("home_id"), "away_id": match.get("away_id"),
              "league_id": match.get("league_id"), "season": match.get("season"), "league": match.get("league")}
    out = (args.output_dir or run / "fichas" / str(args.fixture_id)).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    with api_client(ROOT, confirm_external=args.confirm_external, max_calls=args.max_api_calls,
                    journal_path=out / "api_requests.jsonl", argv=list(sys.argv[1:] if argv is None else argv)) as client:
        inputs = collect_inputs(client, target, history=args.history, cutoff=now, live=not client.offline)
        stats = client.statistics()
    print(f"API: {stats.get('new_http_calls', 0)} llamadas nuevas · {stats.get('cache_hits', 0)} desde caché · "
          f"recolector {inputs.get('collector_status')} {inputs.get('request_statuses')}")
    if not inputs["rows_by_id"] or not any(inputs["history_ids"].values()):
        print("Sin historial recuperado: repite con --confirm-external (o sube --max-api-calls).", file=sys.stderr)
        return 1
    dossier = build_dossier(target, inputs["rows_by_id"], inputs["history_ids"], standings=inputs["standings"],
                            injuries=inputs["injuries"], h2h_rows=inputs["h2h_rows"], target_row=inputs["target_row"],
                            domestic_standings=inputs.get("domestic_standings"),
                            history_cap=args.history, now_utc=now.isoformat(), prop_options=_prop_options(args))
    (out / "ficha_partido.json").write_text(json.dumps(dossier, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "ficha_partido.md").write_text(render_markdown(dossier), encoding="utf-8")
    print(f"Suficiencia: {dossier['sufficiency']['status']} · señales: {dossier['context_flags'] or 'ninguna'}")
    print(f"ficha_md: {out / 'ficha_partido.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
