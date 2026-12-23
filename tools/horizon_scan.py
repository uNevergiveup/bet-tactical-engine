"""Escáner por horizonte (D+1, D+2, …) del flujo `hour_batches` (Paso 3 de
docs/PLAN_FLUJO_ANTICIPADO.md). Encadena comandos que ya existen; no crea lógica de red propia.

Por cada fecha Madrid D, en orden:
  1. `prematch_steps.py phase1-run --date D --confirm-external`   (API-Football + Bwin)
  2. `prematch_steps.py phase1-list --first-run --date D --show-run` (sin red: ruta del RUN)
  3. `prematch_steps.py hour-batch-prepare --eval-dir RUN --hour H --date D --confirm-external`
     para H en una rejilla de 2 h desde el inicio de la ventana (15, 17, 19, 21 y 23:00 en el
     perfil `normal`; el lote de las 23:00 cubre hasta el cierre). Solo Bwin, sin API-Football.
     `prepare` ya registra lote, cuotas y observaciones en el ledger.
Se detiene en el primer día con al menos `--min-candidates` candidatos de Nivel A
(`prefinalistas_quant_auto.json`), salvo `--all-days`. Antes de cada día comprueba que el gasto
estimado de API-Football no supere `--max-api-calls`.

Modos: `--plan-only` (por defecto) imprime los comandos y la estimación; `--execute
--confirm-external` los ejecuta uno a uno.

Uso: .venv/bin/python tools/horizon_scan.py --plan-only [--start-date YYYY-MM-DD] [--max-days 3]
     .venv/bin/python tools/horizon_scan.py --execute --confirm-external --start-date YYYY-MM-DD
"""

from __future__ import annotations

import argparse
import json
import re
import os
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

_ROOT = Path(__file__).resolve().parents[1]
for _extra in (_ROOT, _ROOT / "tools"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

TZ = ZoneInfo("Europe/Madrid")
PYTHON = ".venv/bin/python"
# PROVISIONAL (Paso 0(e)): gasto observado de `phase1-run` ≈ 2 llamadas de descubrimiento +
# ≈ 4,6 por fixture con identidad Bwin (96 llamadas / 21 fixtures el 4-dic-2026).
DISCOVERY_API_CALLS = 2
STATS_API_CALLS_PER_FIXTURE = 5
EST_FIXTURES_PER_DAY = 25
DEFAULT_MAX_API_CALLS = 300
BATCH_SPAN_HOURS = 2
LAST_BATCH_HOUR = 23
DEFAULT_WINDOW = ("15:00", "03:00")
RECAPTURE_LEADS_HOURS = (24, 12, 3)

Runner = Callable[[list[str]], tuple[int, str]]


def estimate_day_api_calls(fixtures: int = EST_FIXTURES_PER_DAY) -> int:
    return DISCOVERY_API_CALLS + STATS_API_CALLS_PER_FIXTURE * fixtures


def batch_hours(start: str = DEFAULT_WINDOW[0]) -> list[str]:
    """Rejilla de lotes de 2 h desde el inicio de la ventana; el último (22:00 o 23:00) cubre hasta el cierre."""
    hour = int(start.split(":")[0])
    hours = []
    while hour <= LAST_BATCH_HOUR:
        hours.append(f"{hour:02d}:00")
        hour += BATCH_SPAN_HOURS
    return hours


def window_start(day: date) -> str:
    """Inicio de la ventana de esa jornada según `config/prematch_windows.json`."""
    import prematch_prospective_trial as trial

    _, start, _ = trial.resolve_window(trial.load_window_config(_ROOT)[0], day=day)
    return start.strftime("%H:%M")


def day_commands(day: date, run_dir: str = "<RUN>") -> dict[str, Any]:
    d = day.isoformat()
    return {
        "phase1": [PYTHON, "prematch_steps.py", "phase1-run", "--date", d, "--confirm-external"],
        "locate_run": [PYTHON, "prematch_steps.py", "phase1-list", "--first-run", "--date", d, "--show-run"],
        "prepare": [[PYTHON, "prematch_steps.py", "hour-batch-prepare", "--eval-dir", run_dir, "--hour", h,
                     "--date", d, "--confirm-external"] for h in batch_hours(window_start(day))],
    }


def recapture_hint(run_dir: str = "<RUN>") -> list[str]:
    """Recaptura solo de cuotas Bwin (sin API-Football), Paso 0(f)."""
    return [f"T-{lead}h: {PYTHON} prematch_steps.py odds-capture --eval-dir {run_dir} --fixture-id <FIXTURE_ID> "
            "--confirm-external  (y después hour-batch-prepare del lote para re-evaluar)"
            for lead in RECAPTURE_LEADS_HOURS]


def _lote_paths(stdout: str) -> list[Path]:
    return [Path(m.group(1).strip()) for m in re.finditer(r"lote_json:\s*(\S+)", stdout)]


def _packet_summary(lote_path: Path) -> dict[str, Any]:
    from market_family_inventory import load_and_inventory

    packet_dir = lote_path.parent
    shortlist = packet_dir / "prefinalistas_quant_auto.json"
    candidates = (json.loads(shortlist.read_text(encoding="utf-8")).get("candidates") or []) if shortlist.is_file() else []
    try:
        inventory = load_and_inventory(packet_dir)
    except (OSError, ValueError) as exc:
        inventory = {"families": [], "totals": {}, "error": str(exc)}
    packet = json.loads(lote_path.read_text(encoding="utf-8"))
    return {
        "packet_dir": str(packet_dir),
        "fixtures": len(packet.get("fixtures") or []),
        "markets_seen": {str(f.get("fixture_id")): (f.get("capture_coverage") or {}).get("market_contexts")
                         for f in packet.get("fixtures") or []},
        "options_by_family": {row["family"]: row.get("en_lote", 0) for row in inventory["families"]},
        "authorized": inventory["totals"].get("autorizadas", 0),
        "level_a_candidates": len(candidates),
    }


def _api_calls_spent(run_dir: Path) -> int | None:
    path = run_dir / "prospective_trial/enriched/preselection.json"
    if not path.is_file():
        return None
    usage = json.loads(path.read_text(encoding="utf-8")).get("api_usage") or {}
    sent = usage.get("requests_sent")
    return None if sent is None else int(sent) + DISCOVERY_API_CALLS


def scan(days: list[date], *, runner: Runner, min_candidates: int = 1, all_days: bool = False,
         max_api_calls: int = DEFAULT_MAX_API_CALLS,
         packet_summary: Callable[[Path], dict[str, Any]] = _packet_summary,
         api_spent: Callable[[Path], int | None] = _api_calls_spent) -> dict[str, Any]:
    """Ejecuta el horizonte con un `runner` inyectable; devuelve el resumen (sin escribirlo)."""
    spent = 0
    out_days: list[dict[str, Any]] = []
    status = "SIN_CANDIDATOS_EN_HORIZONTE"
    for day in days:
        estimate = estimate_day_api_calls()
        if spent + estimate > max_api_calls:
            status = f"ABORTADO_PRESUPUESTO_API({spent}+{estimate}>{max_api_calls})"
            break
        cmds = day_commands(day)
        record: dict[str, Any] = {"date": day.isoformat(), "packets": [], "errors": []}
        code, _ = runner(cmds["phase1"])
        if code != 0:
            record["errors"].append(f"phase1-run exit={code}")
            spent += estimate
            out_days.append(record)
            continue
        code, stdout = runner(cmds["locate_run"])
        run_dir = stdout.strip().splitlines()[-1].strip() if code == 0 and stdout.strip() else None
        if not run_dir:
            record["errors"].append("RUN_NO_LOCALIZADO")
            spent += estimate
            out_days.append(record)
            continue
        record["run_dir"] = run_dir
        actual = api_spent(Path(run_dir))
        spent += estimate if actual is None else actual
        record["api_calls"] = estimate if actual is None else actual
        record["api_calls_estimated"] = actual is None
        for cmd in day_commands(day, run_dir)["prepare"]:
            code, stdout = runner(cmd)
            hour = cmd[cmd.index("--hour") + 1]
            if code != 0:
                record["errors"].append(f"prepare {hour} exit={code}")
            for lote in _lote_paths(stdout):
                record["packets"].append({"hour": hour, **packet_summary(lote)})
        record["fixtures"] = sum(p["fixtures"] for p in record["packets"])
        record["authorized"] = sum(p["authorized"] for p in record["packets"])
        record["level_a_candidates"] = sum(p["level_a_candidates"] for p in record["packets"])
        out_days.append(record)
        if record["level_a_candidates"] >= min_candidates:
            status = f"CANDIDATOS_EN_{day.isoformat()}"
            if not all_days:
                break
    return {"status": status, "api_calls_spent": spent, "max_api_calls": max_api_calls, "days": out_days}


def plan(days: list[date], *, max_api_calls: int = DEFAULT_MAX_API_CALLS) -> dict[str, Any]:
    per_day = estimate_day_api_calls()
    return {
        "mode": "PLAN_ONLY",
        "estimate_api_calls_per_day": per_day,
        "estimate_api_calls_total": per_day * len(days),
        "max_api_calls": max_api_calls,
        "within_budget": per_day * len(days) <= max_api_calls,
        "days": [{"date": d.isoformat(), **{k: v for k, v in day_commands(d).items()}} for d in days],
        "recapture": recapture_hint(),
        "notes": [
            "phase1-run gasta API-Football; prepare solo Bwin. La estimación usa constantes PROVISIONAL.",
            "Un lote sin partidos verificados termina con NO_VERIFIED_FIXTURES_IN_HOUR (no es un error del día).",
        ],
    }


def render_markdown(summary: dict[str, Any]) -> str:
    lines = ["# Resumen del horizonte", "", f"Estado: **{summary['status']}** · llamadas API-Football: "
             f"{summary['api_calls_spent']}/{summary['max_api_calls']}", "",
             "| Fecha | Fixtures | Autorizadas | Nivel A | API | Paquetes | Errores |", "|---|---|---|---|---|---|---|"]
    for d in summary["days"]:
        lines.append(f"| {d['date']} | {d.get('fixtures', 0)} | {d.get('authorized', 0)} | "
                     f"{d.get('level_a_candidates', 0)} | {d.get('api_calls', '—')} | "
                     + "<br>".join(f"{p['hour']} `{p['packet_dir']}`" for p in d["packets"]) + " | "
                     + ("; ".join(d["errors"]) or "—") + " |")
    return "\n".join(lines) + "\n"


def _tee_runner(cmd: list[str]) -> tuple[int, str]:
    """Lanza un paso y devuelve su salida completa (se parsea). En terminal muestra solo lo
    importante (estado por partido, avisos, errores); con BET_LOG_MODE=raw, todo."""
    from bet_engine.ops.run_log import RunSummary

    friendly = sys.stdout.isatty() and os.environ.get("BET_LOG_MODE", "").lower() != "raw"
    step = next((a for a in cmd[2:] if not a.startswith("-")), cmd[-1])
    print(f"▶ {step}" if friendly else "$ " + " ".join(cmd), flush=True)
    summary = RunSummary(step)
    proc = subprocess.Popen(cmd, cwd=_ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            env={**os.environ, "BET_LOG_MODE": "raw"})
    lines = []
    for line in proc.stdout or []:
        lines.append(line)
        shown = summary.feed(line)
        if not friendly:
            print(line, end="", flush=True)
        elif shown is not None:
            print(shown, flush=True)
    code = proc.wait()
    if friendly:
        print(f"  {'✓' if code == 0 else '✗'} {step} terminó (código {code})", flush=True)
    return code, "".join(lines)


def _days(start: date, max_days: int) -> list[date]:
    return [start + timedelta(days=i) for i in range(max_days)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    tomorrow = datetime.now(TZ).date() + timedelta(days=1)
    parser.add_argument("--start-date", type=date.fromisoformat, default=tomorrow)
    parser.add_argument("--max-days", type=int, default=3)
    parser.add_argument("--min-candidates", type=int, default=1)
    parser.add_argument("--all-days", action="store_true")
    parser.add_argument("--max-api-calls", type=int, default=DEFAULT_MAX_API_CALLS)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan-only", action="store_true", default=True)
    mode.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm-external", action="store_true")
    parser.add_argument("--out", type=Path, help="Carpeta para horizon_summary.json/.md (por defecto outputs/horizon/<UTC>)")
    args = parser.parse_args(argv)
    days = _days(args.start_date, args.max_days)
    if not args.execute:
        print(json.dumps(plan(days, max_api_calls=args.max_api_calls), ensure_ascii=False, indent=2))
        return 0
    if not args.confirm_external:
        parser.error("--execute requiere --confirm-external (lanza API-Football y Bwin)")
    summary = scan(days, runner=_tee_runner, min_candidates=args.min_candidates, all_days=args.all_days,
                   max_api_calls=args.max_api_calls)
    out = args.out or (_ROOT / "outputs/horizon" / datetime.utcnow().strftime("%Y%m%dT%H%M%SZ"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "horizon_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "horizon_summary.md").write_text(render_markdown(summary), encoding="utf-8")
    print(render_markdown(summary))
    print(f"horizon_summary: {out / 'horizon_summary.json'}")
    return 0 if not summary["status"].startswith("ABORTADO") else 2


if __name__ == "__main__":
    sys.exit(main())
