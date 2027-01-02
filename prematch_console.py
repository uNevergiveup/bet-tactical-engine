"""Contrato máquina de `prematch_steps.py` para la consola local (`bet-console`).

Todo lo de aquí es una capa fina por encima de los comandos existentes:

- `--json` (en cualquier posición de la línea de comandos): el comando corre igual que siempre, pero
  sus mensajes humanos van a **stderr** y en **stdout** se imprime UN único objeto JSON con
  `status`, `reason`, `counts`, `paths`, `next_action`… Códigos de salida en modo JSON:
  `0` ok · `2` necesita acción manual (cola Bwin, competiciones en REVIEW, falta `--confirm-external`,
  respuesta del LLM inválida) · `1` error.
- `day-run`: encadena discover → filter → bwin-scan → stats-fetch → patterns, saltando lo ya hecho.
- `batch-list`: lotes por hora de una corrida con su estado.
- `llm-export` / `llm-import`: encargo del LLM listo para copiar y entrada de la respuesta pegada.
- `xi-read` / `xi-confirm`: lectura de la captura de una alineación y guardado de los 11 y 11 revisados.
- `picks-list`: picks del ledger por partido y tipo (prefinalista, decisión final, respaldo, secundario, pivote).
- `results-settle`: trae los marcadores finales que faltan (API-Football, solo con `--confirm-external`) y
  liquida en el ledger las selecciones y los pivotes de los partidos ya jugados.

Sin el flag `--json` los comandos de siempre se comportan exactamente igual que antes.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import shutil
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

CONTRACT_VERSION = "1.0-console-contract"
EXIT_OK, EXIT_ERROR, EXIT_MANUAL = 0, 1, 2
NEEDS_MANUAL = "NEEDS_MANUAL"

# Resultados registrados durante la ejecución en curso (los consume `run_json`).
_RECORDS: list[dict[str, Any]] = []


def record(step: str, status: str, reason: str, counts: dict[str, Any] | None = None,
           paths: dict[str, Any] | None = None, *, next_action: dict[str, Any] | None = None,
           data: dict[str, Any] | None = None) -> None:
    """Guarda el resultado estructurado de un paso. No imprime nada: lo llama `_print_step_summary`
    (todos los pasos clásicos) y los comandos nuevos de este módulo."""
    _RECORDS.append({
        "step": step, "status": status, "reason": reason, "counts": dict(counts or {}),
        "paths": {k: str(v) for k, v in (paths or {}).items() if v},
        "next_action": next_action, "data": data,
    })


# ─────────────────────────────── modo --json ───────────────────────────────

class _TeeToStderr(io.TextIOBase):
    """Lo que el comando imprime por stdout va a stderr (para el humano) y a un búfer (para parsear)."""

    def __init__(self, stream: Any) -> None:
        self.stream, self.buffer_text = stream, io.StringIO()

    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        return False

    def write(self, text: str) -> int:
        self.buffer_text.write(text)
        try:
            self.stream.write(text)
        except (ValueError, OSError):
            pass
        return len(text)

    def flush(self) -> None:
        with contextlib.suppress(ValueError, OSError):
            self.stream.flush()


_STATUS_LINE = re.compile(r"^\[(hour-batch-[a-z]+)\]\s+(\d+)\s+([A-Z][A-Z_]+)(?:\s*\|\s*(.*))?")
_PATH_LINE = re.compile(r"^\s+([a-z][a-z0-9_]*)(?:\s*\[(\d+)\])?:\s+(/\S+)")


def _parse_output(text: str) -> dict[str, Any]:
    """Extrae estados por partido, rutas y avisos de la salida humana de los comandos hour-batch-*."""
    fixtures: dict[str, dict[str, Any]] = {}
    paths: dict[str, str] = {}
    warnings: list[str] = []
    for line in text.splitlines():
        if m := _STATUS_LINE.match(line):
            fixtures[m.group(2)] = {"status": m.group(3), "reason": m.group(4)}
        elif m := _PATH_LINE.match(line):
            key = m.group(1) + (f"[{m.group(2)}]" if m.group(2) else "")
            paths.setdefault(key, m.group(3))
        elif re.search(r"\[WARN\]|\bAVISO\b|\bAviso\b", line):
            clean = line.strip()
            if clean not in warnings:
                warnings.append(clean)
    return {"fixtures": fixtures, "paths": paths, "warnings": warnings}


def _error_reason(message: str) -> str:
    """Código estable del error (`MISSING_REQUIRED_ARTIFACT`, `NO_VERIFIED_FIXTURES_IN_HOUR`…)."""
    m = re.match(r"\s*([A-Z][A-Z0-9_]{2,})", message or "")
    if m:
        return m.group(1)
    return "ERROR"


def _error_hint(message: str) -> str | None:
    try:
        from bet_engine.ops.run_log import error_hint

        return error_hint(message)
    except Exception:  # noqa: BLE001 - la pista es opcional
        return None


def run_json(argv: list[str], dispatch: Callable[[list[str]], int], *, out: Any = None) -> int:
    """Ejecuta `dispatch(argv)` con stdout desviado a stderr y escribe un único JSON en `out`."""
    out = out if out is not None else sys.stdout
    _RECORDS.clear()
    tee = _TeeToStderr(sys.stderr)
    error: str | None = None
    rc = EXIT_ERROR
    command = next((a for a in argv if not a.startswith("-")), None)
    with contextlib.redirect_stdout(tee):
        try:
            rc = int(dispatch(argv) or 0)
        except SystemExit as exc:  # argparse: uso incorrecto (el mensaje ya fue a stderr)
            rc = exc.code if isinstance(exc.code, int) else EXIT_ERROR
            if rc:
                error = "ARGUMENTOS_INVALIDOS: revisa la línea de comandos (detalle en stderr)"
        except Exception as exc:  # noqa: BLE001 - en modo JSON todo error acaba en el objeto
            error = f"{exc}"
            # Errores controlados del motor (StepError, ValueError…): una línea, como sin --json.
            # Cualquier otra cosa es un fallo inesperado: traza completa en stderr.
            if isinstance(exc, (RuntimeError, ValueError, OSError)):
                print(f"ERROR [{command}]: {exc}", file=sys.stderr)
            else:
                traceback.print_exc(file=sys.stderr)
    payload = build_payload(command, rc, error, tee.buffer_text.getvalue(), list(_RECORDS))
    _RECORDS.clear()
    out.write(json.dumps(payload, ensure_ascii=False) + "\n")
    out.flush()
    return payload["exit_code"]


_UNPREPARED = {
    "HISTORICO_PENDIENTE": (
        "day-run --confirm-external [--allow-bwin-pending]  →  repetir hour-batch-prepare",
        "Falta el histórico estadístico (stats-fetch y patterns de la Fase 1): ejecuta la Fase 1 con "
        "confirmación externa y vuelve a preparar el lote."),
    "CAPTURA_PENDIENTE": (
        "hour-batch-prepare --confirm-external",
        "No hay captura de cuotas utilizable de estos partidos: vuelve a preparar con confirmación externa."),
}


def _unprepared_reason(fixtures: dict[str, dict[str, Any]]) -> tuple[str, str, str] | None:
    """(motivo, comando, pista) si TODOS los partidos del lote quedaron en un estado de espera."""
    statuses = {item["status"] for item in fixtures.values()}
    if len(statuses) == 1:
        only = next(iter(statuses))
        if only in _UNPREPARED:
            return (only, *_UNPREPARED[only])
    return None


def build_payload(command: str | None, rc: int, error: str | None, output: str,
                  records: list[dict[str, Any]]) -> dict[str, Any]:
    parsed = _parse_output(output)
    last = records[-1] if records else None
    status = last["status"] if last else "COMPLETED"
    reason = last["reason"] if last else "OK"
    counts: dict[str, Any] = dict(last["counts"]) if last else {}
    paths: dict[str, str] = {**parsed["paths"], **(last["paths"] if last else {})}
    data = (last or {}).get("data")
    next_action = (last or {}).get("next_action")

    if parsed["fixtures"]:
        by_status: dict[str, int] = {}
        for item in parsed["fixtures"].values():
            by_status[item["status"]] = by_status.get(item["status"], 0) + 1
        counts.setdefault("fixtures_by_status", by_status)

    # Los pasos clásicos dejan su step_json: se adjunta como `data` para que la consola no tenga que
    # adivinar rutas (status trae artifacts_present/next_suggested_command, bwin-list sus conteos...).
    if data is None and paths.get("step_json"):
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(Path(paths["step_json"]).read_text(encoding="utf-8"))

    if error is not None or (rc != EXIT_OK and status != NEEDS_MANUAL):
        exit_code = EXIT_ERROR
        status = "ERROR"
        # Sin excepción: el comando terminó con código ≠ 0. Se explica con su último paso en vez
        # de un EXIT_CODE_n sin contexto.
        message = error or (f"{reason}: el paso {last['step']} terminó con estado {last['status']} (código {rc})"
                            if last else f"EXIT_CODE_{rc}: el comando terminó con código {rc} sin dejar resultado")
        reason = _error_reason(message)
    elif status == NEEDS_MANUAL:
        exit_code, message = EXIT_MANUAL, None
    else:
        exit_code, message = EXIT_OK, None

    if exit_code == EXIT_OK and command == "status" and isinstance(data, dict) and data.get("eval_dir"):
        manual = _manual_pending(Path(data["eval_dir"]))
        counts.update(manual)
        data = {**data, "manual_pending": manual}
    if exit_code == EXIT_OK and next_action is None:
        next_action = _default_next_action(command, status, counts, paths, data)
    if exit_code == EXIT_OK and command == "bwin-list" and _bwin_pending(counts):
        status, reason, exit_code = NEEDS_MANUAL, "BWIN_QUEUE_PENDING", EXIT_MANUAL
        next_action = {
            "command": "bwin-bind --eval-dir RUN --fixture-id FID --event-id EID  →  bwin-verify --confirm-external",
            "hint": f"Hay {_bwin_pending(counts)} partidos sin vínculo Bwin verificado: vincúlalos o déjalos fuera.",
        }

    # Un lote en el que ningún partido llega a analizarse no está «preparado» aunque el comando
    # termine sin error (2026-12-16: 7 de 7 en HISTORICO_PENDIENTE salieron con check verde porque
    # stats-fetch/patterns no se habían ejecutado).
    if exit_code == EXIT_OK and command == "hour-batch-prepare":
        stuck = _unprepared_reason(parsed["fixtures"])
        if stuck:
            status, reason, exit_code = NEEDS_MANUAL, stuck[0], EXIT_MANUAL
            next_action = {"command": stuck[1], "hint": stuck[2]}

    return {
        "schema_version": CONTRACT_VERSION,
        "command": command,
        "ok": exit_code == EXIT_OK,
        "exit_code": exit_code,
        "status": status,
        "reason": reason,
        "error": message,
        "hint": _error_hint(message) if message else None,
        "counts": counts,
        "paths": paths,
        "next_action": next_action,
        "fixtures": parsed["fixtures"],
        "warnings": parsed["warnings"],
        "steps": [{k: r[k] for k in ("step", "status", "reason")} for r in records],
        "data": data,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
    }


def _manual_pending(run: Path) -> dict[str, int]:
    """Trabajo manual visible sin recalcular nada: REVIEW del filtro y cola Bwin guardada por bwin-list."""
    out = {"review_fixtures": 0, "bwin_pending": 0}
    with contextlib.suppress(OSError, ValueError):
        major = json.loads((run / "fixtures_major.json").read_text(encoding="utf-8"))
        out["review_fixtures"] = len(major.get("review") or [])
    with contextlib.suppress(OSError, ValueError):
        queue = json.loads((run / "prospective_trial/bwin/pending_manual_bwin_queue.json").read_text(encoding="utf-8"))
        out["bwin_pending"] = _bwin_pending(queue.get("counts") or {})
    return out


def _bwin_pending(counts: dict[str, Any]) -> int:
    return int(counts.get("pending_manual") or 0) + int(counts.get("incomplete_search") or 0) + int(counts.get("conflict") or 0)


def _default_next_action(command, status, counts, paths, data) -> dict[str, Any] | None:
    if command == "status" and isinstance(data, dict):
        nxt = data.get("next_suggested_command")
        return {"command": nxt, "hint": "Siguiente etapa sugerida por `status`."} if nxt else None
    hints = {
        "phase1-list": ("batch-list --eval-dir RUN --json", "Elige una hora y lanza hour-batch-prepare --hour HH:00."),
        "hour-batch-prepare": ("llm-export --eval-dir RUN --hour HH:00 --stage preseleccion",
                               "Pasa el encargo de preselección al LLM y guarda prefinalistas.json con llm-import."),
        "hour-batch-research": ("hour-batch-refresh --eval-dir RUN --hour HH:00 --shortlist PREFINALISTAS",
                                "Pega los informes de Gemini en research/responses (llm-import --stage research) y cierra."),
        "hour-batch-refresh": ("llm-export --eval-dir RUN --hour HH:00 --fixture-id FID --stage cierre",
                               "Pasa el encargo de cierre al LLM y valida su respuesta con llm-import."),
        "day-run": ("batch-list --eval-dir RUN --json", "Elige lote y lanza hour-batch-prepare."),
        "llm-import": ("hour-batch-close-capture --eval-dir RUN --hour HH:00 --confirm-external",
                       "A 10–30 min del inicio, captura el cierre de la casa para medir el CLV del respaldo."),
    }
    if command in hints:
        cmd, hint = hints[command]
        return {"command": cmd, "hint": hint}
    return None


# ─────────────────────────────── utilidades comunes ───────────────────────────────

def _now(steps, args) -> datetime:
    return steps._now_utc(getattr(args, "asof", None))


def _rel_counts(recon: dict[str, Any]) -> dict[str, int]:
    return {k: int(v) for k, v in (recon.get("counts") or {}).items()}


def _human(lines: list[str]) -> None:
    for line in lines:
        print(line)


# ─────────────────────────────── day-run ───────────────────────────────

STAGES = ("discover", "filter", "bwin-scan", "stats-fetch", "patterns")


def _day_run_dir(steps, args, now: datetime) -> tuple[Path, Path, datetime, datetime, bool]:
    """Carpeta de la corrida del día: --eval-dir, o la primera corrida de fase 1 de esa fecha, o una nueva."""
    root, default_dir, begin, end = steps._resolve_eval_dir(args, now)
    if args.eval_dir:
        return root, args.eval_dir.expanduser().resolve(), begin, end, not args.eval_dir.exists()
    import bookmakers

    stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
    fresh = default_dir.with_name(f"{default_dir.name}_fase1_{stamp}")
    try:
        first = steps._first_phase1_run(root, begin.date(), now)
    except steps.StepError:
        return root, fresh, begin, end, True
    casa = getattr(args, "casa", None)
    if casa and bookmakers.run_bookmaker(first) != casa:
        # La primera corrida del día es de la otra casa: esta casa lleva su propia corrida.
        for other in sorted(first.parent.glob(f"{default_dir.name}_fase1_*")):
            if other.is_dir() and (other / bookmakers.FILENAME).is_file() and bookmakers.run_bookmaker(other) == casa:
                return root, other, begin, end, False
        if (first / "fixtures.json").is_file():  # mismos partidos de API-Football: no repetir discover
            fresh.mkdir(parents=True, exist_ok=True)
            (fresh / "fixtures.json").write_bytes((first / "fixtures.json").read_bytes())
        return root, fresh, begin, end, True
    return root, first, begin, end, False


def cmd_day_run(args: argparse.Namespace, steps) -> int:
    """Fase 1 idempotente y con paradas manuales explícitas (NEEDS_MANUAL, exit 2 en --json)."""
    now = _now(steps, args)
    root, run, begin, end = None, None, None, None
    args.date = args.date or now.astimezone(steps.trial.TZ).date().isoformat()
    root, run, begin, end, created = _day_run_dir(steps, args, now)
    run.mkdir(parents=True, exist_ok=True)
    meta = run / "phase1_run.json"
    if not meta.is_file():  # así `phase1-list --first-run` y el propio day-run la reencuentran
        steps._atomic_json(meta, {
            "started_at_utc": now.isoformat(), "window_date_madrid": args.date, "created_by": "day-run",
            "window": {"start_madrid": begin.isoformat(), "end_madrid": end.isoformat()},
        })
    import bookmakers

    casa = bookmakers.bind_run_bookmaker(run, getattr(args, "casa", None))
    casa_nombre = bookmakers.NOMBRES[casa]
    print(f"[day-run] corrida: {run}" + (" (nueva)" if created else " (reutilizada)") + f" · casa: {casa_nombre}",
          flush=True)

    common = ["--root", str(root), "--eval-dir", str(run), "--date", args.date,
              "--start", begin.strftime("%H:%M"), "--end", end.strftime("%H:%M")]
    parser = steps.build_parser()
    stages: list[dict[str, Any]] = []

    def run_stage(name: str, *options: str) -> None:
        print(f"[day-run] ▸ {name}", flush=True)
        stage_args = parser.parse_args([name, *common, *options])
        stage_args.command = name
        if stage_args.func(stage_args):
            raise steps.StepError(f"DAY_RUN_STAGE_FAILED: {name}")
        stages.append({"stage": name, "action": "RAN"})

    def skip(name: str, why: str) -> None:
        print(f"[day-run] = {name}: ya hecho ({why})", flush=True)
        stages.append({"stage": name, "action": "SKIPPED", "reason": why})

    def stop(reason: str, hint: str, command: str, extra: dict[str, Any] | None = None) -> int:
        stage = reason.split(":")[-1] if ":" in reason else None
        stages.append({"stage": stage, "action": "BLOCKED", "reason": reason})
        print(f"[day-run] ⏸ {reason}\n   {hint}\n   → {command}", flush=True)
        record("day-run", NEEDS_MANUAL, reason, {}, {"eval_dir": run},
               next_action={"command": command, "hint": hint},
               data={"eval_dir": str(run), "casa": casa, "stages": stages, **(extra or {})})
        return 0  # sin --json el humano ya lo ha leído; con --json NEEDS_MANUAL → exit 2

    again = (f"day-run --eval-dir {run} --date {args.date} --start {begin:%H:%M} --end {end:%H:%M} --casa {casa}")
    confirm_hint = (f"Esta etapa usa red (API-Football o {casa_nombre}). "
                    "Repite con --confirm-external cuando quieras lanzarla.")

    # 1) discover — reutiliza fixtures.json si existe (cmd_discover ya lo hace sin red).
    if (run / "fixtures.json").is_file():
        skip("discover", "fixtures.json presente")
    elif not args.confirm_external:
        return stop("CONFIRM_EXTERNAL_REQUIRED:discover", confirm_hint, again + " --confirm-external")
    else:
        run_stage("discover")

    # 2) filter — sin red; se repite si cambió fixtures.json o el registro de competiciones.
    major = run / "fixtures_major.json"
    registry = root / "config/competition_registry.json"
    stale = (not major.is_file() or (run / "fixtures.json").stat().st_mtime > major.stat().st_mtime
             or (registry.is_file() and registry.stat().st_mtime > major.stat().st_mtime))
    if stale:
        run_stage("filter", "--policy", args.policy)
    else:
        skip("filter", "fixtures_major.json al día")
    _, major_doc = steps._load_major_doc(run)
    review = major_doc.get("review") or []
    if review and not args.allow_review:
        import phase1_review as pr

        groups = [{k: g[k] for k in ("league_id", "country", "league", "reason")} | {"fixtures": len(g["fixtures"])}
                  for g in pr.filter_review_groups(major_doc)]
        report = steps._write_review_report(run, "filter", now)
        return stop(
            "REVIEW_COMPETITIONS_PENDING:filter",
            f"{len(review)} partidos en {len(groups)} competiciones en REVIEW. Clasifícalas con "
            f"`registry-add --league-id N --tier 1|2|cup|amistoso|descartar --evidence \"…\"` o sigue sin ellas con --allow-review. "
            f"Informe: {report}",
            again + " --allow-review" + (" --confirm-external" if args.confirm_external else ""),
            {"review_competitions": groups, "review_report": str(report)},
        )

    # 3) bwin-scan — red (navegador). Se salta si ya hay reconciliación guardada.
    # Si el filtro admite después partidos que el escaneo no vio (competición recién clasificada), se repite.
    recon_path = run / "prospective_trial/bwin/bwin_scan_reconciliation.json"
    unscanned = 0
    if recon_path.is_file():
        rows = steps._read_json(recon_path).get("all")
        if rows is not None:
            scanned = {int(r["fixture_id"]) for r in rows}
            unscanned = sum(int(f["fixture_id"]) not in scanned for f in major_doc.get("fixtures") or [])
    if recon_path.is_file() and not unscanned:
        skip("bwin-scan", "reconciliación Bwin presente")
    elif not major_doc.get("fixtures"):
        skip("bwin-scan", "no hay partidos elegibles")
    elif not args.confirm_external:
        return stop("CONFIRM_EXTERNAL_REQUIRED:bwin-scan",
                    confirm_hint + (f" Hay {unscanned} partidos nuevos sin buscar." if unscanned else ""),
                    again + " --confirm-external")
    else:
        # Una página por competición: con pocas, los días cargados dejan ligas sin abrir.
        leagues = len({f.get("league_id") for f in major_doc["fixtures"]})
        run_stage("bwin-scan", "--confirm-external", "--max-country-pages", str(min(max(leagues, 8), 40)))
    run_stage("bwin-list", "--include-verified")
    recon = steps._bwin_reconcile_records(run, major_doc, steps._now_utc(getattr(args, "asof", None)))
    pending = recon["pending_manual"] + recon["incomplete_search"] + recon["conflicts"]
    if pending and not args.allow_bwin_pending:
        queue = [{k: r.get(k) for k in ("fixture_id", "kickoff_madrid", "country", "league", "home", "away",
                                        "bwin_state", "reason")} for r in pending]
        return stop(
            "BWIN_QUEUE_PENDING:bwin-list",
            (f"{len(pending)} partidos sin vínculo {casa_nombre} verificado. Vincúlalos con `bwin-bind` + "
             "`bwin-verify --confirm-external`, o sigue sin ellos con --allow-bwin-pending."
             if casa == "bwin" else
             f"{len(pending)} partidos sin vínculo {casa_nombre} verificado (no están en su web o hay dudas de "
             "identidad). Pega su enlace con `bwin-bind --fixture-id N --url https://www.yosports.es/#/event/<id> "
             "--confirm-external` (abre el evento y comprueba equipos y hora), o sigue sin ellos con "
             "--allow-bwin-pending."),
            again + " --allow-bwin-pending" + (" --confirm-external" if args.confirm_external else ""),
            {"bwin_queue": queue, "bwin_counts": _rel_counts(recon)},
        )

    # 4) stats-fetch — red. Se salta si todos los verificados con margen ya tienen histórico.
    pre_path = run / "prospective_trial/enriched/preselection.json"
    verified = {int(r["fixture_id"]) for r in steps._bwin_reconcile_records(
        run, major_doc, steps._now_utc(getattr(args, "asof", None)),
        min_lead_minutes=steps.STATS_MIN_LEAD_MINUTES)["verified"]}
    no_history_reason = None
    if not verified:
        no_history_reason = "No había partidos verificados con margen para recoger histórico y generar el ranking."
        skip("stats-fetch", "sin partidos verificados con margen")
    else:
        have = set()
        if pre_path.is_file():
            have = {int(m["fixture_id"]) for m in steps._read_json(pre_path).get("matches") or [] if m.get("fixture_id")}
        missing = sorted(verified - have)
        if not missing:
            skip("stats-fetch", "histórico completo para los verificados")
        elif not args.confirm_external:
            return stop("CONFIRM_EXTERNAL_REQUIRED:stats-fetch", confirm_hint + f" Faltan {len(missing)} partidos.",
                        again + " --confirm-external" + (" --allow-bwin-pending" if args.allow_bwin_pending else ""),
                        {"missing_history": missing})
        else:
            run_stage("stats-fetch")

    # 5) patterns — sin red; se repite si el ranking no corresponde al histórico actual.
    if no_history_reason is None:
        rank_path = run / "prospective_trial/tactical/tactical_signal_engine.json"
        rank_ok = rank_path.is_file() and pre_path.is_file() and (
            (steps._read_json(rank_path).get("sources") or {}).get("preselection_sha256") == steps._sha256_file(pre_path))
        if rank_ok:
            skip("patterns", "ranking al día con el histórico")
        else:
            run_stage("patterns")

    report = steps._write_phase1_list(run, now_utc=steps._now_utc(getattr(args, "asof", None)),
                                      min_lead=args.min_lead, filename="ranking_fase1.md",
                                      no_history_reason=no_history_reason)
    print(f"[day-run] ✓ fase 1 completa. Ranking: {report}", flush=True)
    record("day-run", "COMPLETED", "PHASE1_READY", _rel_counts(recon),
           {"eval_dir": run, "ranking_md": report},
           next_action={"command": f"batch-list --eval-dir {run} --json",
                        "hint": "Elige un lote por hora y lanza hour-batch-prepare --hour HH:00."},
           data={"eval_dir": str(run), "casa": casa, "stages": stages})
    return 0


# ─────────────────────────────── batch-list ───────────────────────────────

def _latest_packet(folder: Path) -> tuple[Path | None, dict[str, Any]]:
    """Paquete activo del lote.

    No basta con el lote.json más reciente (2026-12-17, lote de las 20:00): un reintento de
    hour-batch-prepare con --fixture-id crea un paquete nuevo solo con esos partidos, y la consola
    dejaba de ver el paquete de 22 partidos donde estaban los prefinalistas y los encargos de
    research. Orden: (1) el paquete que nombra el packet_id de un prefinalistas.json (research,
    refresh y cierre siguen ese id); (2) el más reciente con algún partido sin error; (3) el más
    reciente.
    """
    packets: dict[str, tuple[str, Path, dict[str, Any]]] = {}
    for lote in (folder / "packets").glob("*/lote.json") if folder.is_dir() else []:
        try:
            doc = json.loads(lote.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        packets[lote.parent.name] = (str(doc.get("created_at_utc") or ""), lote.parent, doc)
    if not packets:
        return None, {}
    named: list[tuple[str, Path, dict[str, Any]]] = []
    for _, path, _ in packets.values():
        try:
            pid = json.loads((path / "prefinalistas.json").read_text(encoding="utf-8-sig")).get("packet_id")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(pid, str) and pid in packets:
            named.append(packets[pid])
    usable = [p for p in packets.values()
              if any(not str(f.get("status") or "").startswith("ERROR") for f in (p[2].get("fixtures") or []))]
    best = max(named or usable or list(packets.values()), key=lambda p: p[0])
    return best[1], best[2]


def _latest_refresh(packet: Path, fixture_id: int | None = None, refresh_id: str | None = None) -> Path | None:
    root = packet / "refresh"
    if not root.is_dir():
        return None
    if refresh_id:
        return root / refresh_id if (root / refresh_id).is_dir() else None
    for folder in sorted((d for d in root.iterdir() if d.is_dir()), key=lambda d: d.name, reverse=True):
        if fixture_id is None and (folder / "cierre.json").is_file():
            return folder
        if fixture_id is not None and (folder / str(fixture_id) / "revision_final_codex_argon.md").is_file():
            return folder
    return None


def _prefinalist_ids(packet: Path, *, paper: bool = False) -> list[int]:
    """fixture_id de los prefinalistas elegidos (únicos, en orden); [] si aún no hay prefinalistas.json válido.

    Los candidatos `role = paper` (prueba del tope 3 + 1, 2026-12-18) no tienen research, refresh ni cierre:
    quedan fuera de la lista normal (la del selector del cierre) y salen aparte con `paper=True`.
    Un partido con candidato normal y en papel cuenta como normal."""
    try:
        doc = json.loads((packet / "prefinalistas.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    normal: list[int] = []
    papel: list[int] = []
    for c in (doc.get("candidates") or []) if isinstance(doc, dict) else []:
        try:
            fid = int(c.get("fixture_id"))
        except (AttributeError, TypeError, ValueError):
            continue
        target = papel if c.get("role") == "paper" else normal
        if fid not in target:
            target.append(fid)
    if paper:
        return [f for f in papel if f not in normal]
    return normal


def _batch_state(folder: Path) -> dict[str, Any]:
    packet, lote = _latest_packet(folder)
    info: dict[str, Any] = {"state": "SIN_PREPARAR", "packet_dir": None, "prefinalistas": False,
                            "research_requests": 0, "research_responses": 0, "research_pending": 0, "research_sources": {},
                            "research_reviews": {},
                            "refresh_dir": None,
                            "cierres_llm": 0, "cierres_total": 0}
    if packet is None:
        return info
    info.update(state="PREPARADO", packet_dir=str(packet), packet_fixtures=len(lote.get("fixtures") or []),
                prefinalistas=(packet / "prefinalistas.json").is_file(),
                teams={str(f.get("fixture_id")): {"home": f.get("home"), "away": f.get("away")}
                       for f in (lote.get("fixtures") or []) if f.get("fixture_id") is not None})
    info["prefinalist_ids"] = _prefinalist_ids(packet)
    info["paper_ids"] = _prefinalist_ids(packet, paper=True)
    info["research_requests"] = len(list(packet.glob("events/*/research/requests/encargo_*.md")))
    # Un archivo de respuesta que solo trae la plantilla («INFORME PENDIENTE») no es un informe:
    # se cuenta aparte para que la consola no lo muestre como guardado (2026-12-13).
    from bet_engine.analytics.early_tactical_scout import RESEARCH_PLACEHOLDER
    responses = list(packet.glob("events/*/research/responses/*.md"))
    pending = [f for f in responses if RESEARCH_PLACEHOLDER in f.read_text(encoding="utf-8", errors="replace")]
    info["research_responses"] = len(responses) - len(pending)
    info["research_pending"] = len(pending)
    # Fuente real de cada informe ya pegado (fixture_id -> gemini/perplexity/deepseek/no_declarada).
    from bet_engine.analytics.research_text import SOURCE_UNDECLARED, declared_source
    sources: dict[str, str] = {}
    reviews: dict[str, Any] = {}
    for f in responses:
        if f in pending:
            continue
        head = f.read_text(encoding="utf-8", errors="replace")[:4000]
        sources[f.parent.parent.parent.name] = declared_source(head) or SOURCE_UNDECLARED
        reviews[f.parent.parent.parent.name] = _saved_contrast(f)
    info["research_sources"] = sources
    # Contraste informe–ficha por fixture_id, mismo formato que `data.revision` de llm-import (2026-12-29).
    info["research_reviews"] = reviews
    if info["research_requests"]:
        info["state"] = "RESEARCH"
    refresh = _latest_refresh(packet)
    if refresh is not None:
        fixtures = [d for d in refresh.iterdir() if d.is_dir() and (d / "revision_final_codex_argon.md").is_file()]
        info.update(state="CIERRE", refresh_dir=str(refresh), cierres_total=len(fixtures),
                    cierres_llm=sum((d / "resultado_cierre_llm.md").is_file() for d in fixtures))
    return info


def list_batches(steps, run: Path, now: datetime) -> list[dict[str, Any]]:
    from prematch_hour_batch import _batch_end, _kickoff, _window_bounds, batch_grid

    begin, end = _window_bounds(run, steps)
    _, major = steps._load_major_doc(run)
    rows = steps._bwin_reconcile_records(run, major, now, min_lead_minutes=0)["all"]
    timed = [(r, _kickoff(steps, r).astimezone(steps.trial.TZ)) for r in rows
             if r.get("kickoff_utc") or r.get("kickoff_madrid")]
    slot = begin.replace(minute=0, second=0, microsecond=0)
    grid = batch_grid(begin, end)
    batches = []
    while slot < end:
        batch_end = _batch_end(run, steps, slot)
        # Como en `prepare`: el último lote incluye un partido a la hora exacta de cierre de la ventana.
        inside = [(r, k) for r, k in timed if slot <= k < batch_end or k == batch_end == end]
        folder = run / "hour_batches" / slot.strftime("%Y-%m-%d_%H%M")
        if (inside and (grid is None or slot in grid)) or folder.is_dir():
            verified = [r for r, _ in inside if r["identity_state"] == "VERIFIED"]
            first = min((k for _, k in inside), default=None)
            batches.append({
                "hour": slot.strftime("%H:%M"),
                "date": slot.date().isoformat(),
                "from_madrid": slot.isoformat(),
                "to_madrid": batch_end.isoformat(),
                "fixtures": len(inside),
                "verified": len(verified),
                "starts_this_hour": sum(1 for _, k in inside if k.hour == slot.hour and k.date() == slot.date()),
                "first_kickoff_madrid": first.isoformat() if first else None,
                "lead_minutes_first": round((first - now).total_seconds() / 60, 1) if first else None,
                "past": batch_end <= now,
                # Rejilla fija: el lote sigue visible mientras le quede un partido por empezar.
                "open_until": max(k for _, k in inside).isoformat() if grid is not None and inside else None,
                "folder": str(folder),
                "fixture_ids": [r["fixture_id"] for r, _ in sorted(inside, key=lambda x: x[1])],
                **_batch_state(folder),
            })
        slot += timedelta(hours=1)
    _mark_hidden(batches, now)
    return batches


def _mark_hidden(batches: list[dict[str, Any]], now: datetime) -> None:
    """Marca los lotes SIN_PREPARAR que ya no tiene sentido mostrar (solo visualización).

    - HORA_PASADA: su hora de inicio ya terminó (a las 3:01 el lote de las 3 sale).
    - CUBIERTO_POR_LOTE: su hora de inicio cae dentro del tramo de un lote anterior ya preparado
      (preparar el de las 20:00 cubre 20:00–22:00, así que el de las 21:00 sobra).
    Un lote ya preparado nunca se oculta: aún puede tener research o cierre pendiente.
    """
    prepared = [(datetime.fromisoformat(b["from_madrid"]), datetime.fromisoformat(b["to_madrid"]))
                for b in batches if b["state"] != "SIN_PREPARAR"]
    for b in batches:
        b["hidden"], b["hidden_reason"] = False, None
        if b["state"] != "SIN_PREPARAR":
            continue
        start = datetime.fromisoformat(b["from_madrid"])
        if (datetime.fromisoformat(b["open_until"]) if b.get("open_until") else start + timedelta(hours=1)) <= now:
            b["hidden"], b["hidden_reason"] = True, "HORA_PASADA"
        elif any(ps < start < pe for ps, pe in prepared):
            b["hidden"], b["hidden_reason"] = True, "CUBIERTO_POR_LOTE"


def cmd_batch_list(args: argparse.Namespace, steps) -> int:
    now = _now(steps, args)
    run = args.eval_dir.expanduser().resolve()
    all_batches = list_batches(steps, run, now)
    batches = [b for b in all_batches if not b["hidden"]]
    hidden = [b for b in all_batches if b["hidden"]]
    _human([f"Lotes de {run}", "", "| Hora | Tramo | Partidos | Verificados | Estado |", "|---|---|---:|---:|---|"])
    for b in batches:
        tramo = f"{b['from_madrid'][11:16]}–{b['to_madrid'][11:16]}"
        _human([f"| {b['date']} {b['hour']} | {tramo} | {b['fixtures']} | {b['verified']} | {b['state']}"
                + (" (pasado)" if b["past"] else "") + " |"])
    open_ = [b for b in batches if not b["past"] and b["verified"]]
    record("batch-list", "COMPLETED", "BATCHES_LISTED",
           {"batches": len(batches), "open_with_verified": len(open_)}, {"eval_dir": run},
           next_action=({"command": f"hour-batch-prepare --eval-dir {run} --hour {open_[0]['hour']} --confirm-external",
                         "hint": "Primer lote abierto con partidos verificados."} if open_ else None),
           data={"eval_dir": str(run), "casa": __import__("bookmakers").run_bookmaker(run), "batches": batches,
                 "hidden_batches": [{"hour": b["hour"], "date": b["date"], "hidden_reason": b["hidden_reason"]}
                                    for b in hidden]})
    return 0


# ─────────────────────────────── picks-list ───────────────────────────────

def cmd_picks_list(args: argparse.Namespace, steps) -> int:
    """Picks del ledger por partido: prefinalistas, decisión final, respaldo, secundarios, pivotes."""
    from bet_engine.ledger import picks_view
    from bet_engine.ledger.store import default_db_path

    db = args.db or default_db_path(args.root)
    if args.all_dates:
        date_from = date_to = None
    else:
        date_from, date_to = picks_view.date_window(args.date, args.days)
    doc = picks_view.list_picks(db, date_from=date_from, date_to=date_to, packet_id=args.packet,
                                fixture_id=args.fixture_id)
    rango = "todas las fechas" if args.all_dates else f"{date_from} → {date_to}"
    _human([f"Picks del ledger ({rango}) · {db}", ""])
    for m in doc["matches"]:
        _human([f"## {m.get('match') or m['fixture_id']} · {m.get('kickoff_madrid') or m.get('kickoff_utc')} · "
                f"decisión {m.get('decision_final') or '—'}"])
        for p in m["picks"]:
            if not p["vigente"] and not args.history:
                continue
            odd = f" @ {p['cuota']:g}" if p.get("cuota") else ""
            sel = p.get("seleccion") or p.get("selection_id") or "—"
            head = f"{p['mercado']} → " if p.get("mercado") else ""
            _human([f"- [{p['tipo_label']}{'' if p['vigente'] else ' · histórico'}] {head}{sel}{odd} · {p['estado']}"])
        _human([""])
    record("picks-list", "COMPLETED", "PICKS_LISTED",
           {"matches": len(doc["matches"]), **doc["counts"]}, {"db": db},
           data={"date_from": str(date_from) if date_from else None, "date_to": str(date_to) if date_to else None,
                 **doc})
    return 0


# ─────────────────────────────── mantenimiento de competiciones ───────────────────────────────

def cmd_league_maintenance(args: argparse.Namespace, steps) -> int:
    """Competiciones del registro con su cobertura medida en la casa y una sugerencia (solo lectura)."""
    from bet_engine.context import league_maintenance as lm

    root = args.root.expanduser().resolve()
    doc = lm.build_overview(root)
    rows = doc["competiciones"]
    if args.estado != "todas":
        if args.estado == "sugeridas":
            rows = [r for r in rows if r["sugerencia"] in ("SUGERIR_DESCARTE", "REVISAR")]
        else:
            rows = [r for r in rows if r["estado"] == {"activas": "ACTIVA", "descartadas": "DESCARTADA"}[args.estado]]
    t = doc["totales"]
    _human([f"Competiciones del registro: {t['competiciones']} ({t['activas']} activas, {t['descartadas']} descartadas) · "
            f"{doc['corridas_analizadas']} corridas analizadas", ""])
    for r in rows:
        if args.estado == "todas" and r["sugerencia"] in ("OK", "CONSERVADA", "DESCARTADA", "SIN_DATOS") and not args.verbose:
            continue
        _human([f"- [{r['sugerencia']}] {r['pais']} · {r['nombre']} (id {r['league_id']}) — {r['motivo_sugerencia']}"])
    record("league-maintenance", "COMPLETED", "LEAGUES_LISTED", {k: v for k, v in t.items()},
           {"registry": root / lm.REGISTRY_RELATIVE}, data=doc)
    return 0


def cmd_league_maintenance_apply(args: argparse.Namespace, steps) -> int:
    """Descarta, reactiva o marca como «conservar» una o varias competiciones del registro."""
    from bet_engine.context import league_maintenance as lm

    root = args.root.expanduser().resolve()
    results = lm.apply_action(root / lm.REGISTRY_RELATIVE, args.league_id, args.action,
                              evidence=args.evidence or "", tier=args.tier, season=args.season)
    for r in results:
        _human([f"[league-maintenance-apply] {r['accion']}: {r['competicion']} (league_id={r['league_id']})"])
    record("league-maintenance-apply", "COMPLETED", f"LEAGUES_{args.action.upper()}",
           {"competiciones": len(results)}, {"registry": root / lm.REGISTRY_RELATIVE},
           data={"accion": args.action, "resultados": results})
    return 0


# ─────────────────────────────── results-settle ───────────────────────────────

def _ledger_cli(root: Path):
    """`tools/ledger_cli.py` como módulo (la carpeta `tools` no es un paquete)."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("_ledger_cli_console", Path(root) / "tools" / "ledger_cli.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _fetch_scores_for_picks(args: argparse.Namespace, db: Path) -> dict[str, Any]:
    """Marcadores solo de los partidos con picks de `--date/--days` que ya pueden haber terminado
    (`settlement_timing.FIRST_CHECK`) y aún no tienen marcador guardado, más los terminados a los que les
    faltaban datos para algún pick: una llamada cubre 20 partidos."""
    from bet_engine.acquisition.deep_api import api_client
    from bet_engine.ledger import paper_settlement, picks_view, settlement_timing

    outputs = Path(args.root) / "outputs"
    date_from, date_to = picks_view.date_window(args.date, args.days)
    doc = picks_view.list_picks(db, date_from=date_from, date_to=date_to, outputs_root=outputs)
    limit = datetime.now(timezone.utc) - settlement_timing.FIRST_CHECK
    ids, recheck = [], []
    for m in doc["matches"]:
        kickoff = picks_view._parse_dt(m.get("kickoff_utc") or m.get("kickoff_madrid"))
        if kickoff is None or kickoff > limit:
            continue
        if m.get("marcador") is None:
            ids.append(m["fixture_id"])
        elif (any(p["vigente"] and p["liquidacion"] in (None, "SIN_LIQUIDACION")
                  and p["familia"] in settlement_timing.SUPPORTED_FAMILIES for p in m["picks"])
              and settlement_timing.needs_recheck(
                  paper_settlement._final_score_doc(outputs, m["fixture_id"]), kickoff)):
            recheck.append(m["fixture_id"])
    if not ids and not recheck:
        return {"requested": 0, "written": 0, "fixtures": []}
    with api_client(Path(args.root), confirm_external=True, max_calls=args.max_api_calls, fresh=True) as client:
        res = paper_settlement.fetch_final_scores(client, sorted(ids), outputs_root=outputs, recheck=recheck)
        return {**res, "fixtures": sorted([*ids, *recheck]), "llamadas_api": client.new_calls}


def _unsettled(args: argparse.Namespace, db: Path, fetched: dict[str, Any] | None,
               settled: dict[str, Any]) -> list[dict[str, Any]]:
    """Partidos empezados de `--date/--days` (sin fecha: ayer y hoy) con picks sin liquidar, y por qué."""
    from bet_engine.ledger import match_orientation, paper_settlement, picks_view, settlement_timing

    outputs = Path(args.root) / "outputs"
    date_from, date_to = picks_view.date_window(args.date, args.days if args.date else 2)
    matches = picks_view.list_picks(db, date_from=date_from, date_to=date_to, outputs_root=outputs)["matches"]
    summaries = {}
    for m in matches:
        doc = paper_settlement._final_score_doc(outputs, m["fixture_id"]) if m.get("marcador") else None
        if isinstance(doc, dict) and isinstance(doc.get("match_summary"), dict):
            summaries[m["fixture_id"]] = match_orientation.drop_empty_stats(doc["match_summary"])
    return settlement_timing.unsettled_matches(
        matches, now=datetime.now(timezone.utc), fetched=fetched, summaries=summaries,
        mismatched=settled.get("equipos_no_coinciden") or [])


def cmd_results_settle(args: argparse.Namespace, steps) -> int:
    """Marcadores finales y liquidación de lo ya jugado: `settle-paper [--fetch-scores]` con contrato JSON.
    Sin `--confirm-external` solo liquida con los marcadores que ya están en disco (sin red)."""
    from bet_engine.ledger import settlement_timing
    from bet_engine.ledger.store import default_db_path

    cli = _ledger_cli(args.root)
    db = args.db or default_db_path(args.root)
    fetched: dict[str, Any] | None = None
    if args.confirm_external and args.date:
        fetched = _fetch_scores_for_picks(args, db)
    elif args.confirm_external:
        fetched = cli.fetch_scores(db, max_api_calls=args.max_api_calls)
        _human([f"Marcadores pedidos a API-Football: {fetched.get('requested', 0)} · nuevos {fetched.get('written', 0)}"
                + (f" · sin terminar {fetched['not_finished']}" if fetched.get("not_finished") else "")])
        for err in fetched.get("errors") or []:
            _human([f"AVISO {err}"])
    settled = cli.settle_paper(db)
    piv = settled.get("pivots") or {}
    _human([f"Liquidadas {settled.get('settled', 0)} selecciones (nulas {settled.get('void', 0)}) y "
            f"{piv.get('settled', 0)} pivotes · sin marcador {settled.get('sin_marcador', 0)}"])
    for fid in settled.get("equipos_no_coinciden") or []:
        _human([f"AVISO partido {fid}: el marcador guardado es de otros equipos; no se liquida"])
    for fid in (fetched or {}).get("marcador_distinto") or []:
        _human([f"AVISO partido {fid}: API-Football da ahora otro marcador que el guardado; revísalo, no se cambia solo"])
    unsettled = _unsettled(args, db, fetched, settled)
    if unsettled:
        _human(["Sin liquidar:", *[f"- {r['texto']}" for r in unsettled]])
    counts = {"scores_requested": (fetched or {}).get("requested", 0), "scores_new": (fetched or {}).get("written", 0),
              "settled": settled.get("settled", 0), "void": settled.get("void", 0),
              "resettled": settled.get("resettled", 0), "pivots_settled": piv.get("settled", 0),
              "sin_marcador": settled.get("sin_marcador", 0),
              "sin_liquidar": len({r["fixture_id"] for r in unsettled}),
              "llamadas_api": (fetched or {}).get("llamadas_api", 0)}
    errors = (fetched or {}).get("errors") or []
    record("results-settle", "COMPLETED", "RESULTS_SETTLED" if args.confirm_external else "SETTLED_LOCAL_ONLY",
           counts, {"db": db},
           next_action=None if args.confirm_external else {
               "command": "results-settle --confirm-external",
               "hint": "Sin --confirm-external no se piden marcadores nuevos a API-Football."},
           data={"fetch": fetched, "settle": settled, "errors": errors, "sin_liquidar": unsettled,
                 "texto_ayuda": settlement_timing.HELP_TEXT})
    return 0


# ─────────────────────────────── llm-export / llm-import ───────────────────────────────

def _scope_args(args: argparse.Namespace) -> argparse.Namespace:
    """Namespace compatible con prematch_hour_batch._scope (mismos defaults que los hour-batch-*)."""
    for name in ("start", "end", "window", "asof"):
        if not hasattr(args, name):
            setattr(args, name, None)
    return args


def resolve_llm_target(steps, args: argparse.Namespace) -> dict[str, Any]:
    """Rutas del encargo y de la respuesta esperada según la etapa (preseleccion, research o cierre)."""
    from prematch_hour_batch import _scope

    _, run, slot, folder = _scope(_scope_args(args), steps, _now(steps, args))
    packet, _ = _latest_packet(folder)
    if packet is None:
        raise steps.StepError(f"BATCH_NOT_PREPARED: lanza antes hour-batch-prepare --hour {slot:%H:%M}")
    stage = args.stage
    fid = args.fixture_id
    if stage == "auto":
        if fid is None:
            stage = "preseleccion"
        elif _latest_refresh(packet, fid, getattr(args, "refresh_id", None)) is not None:
            stage = "cierre"
        else:
            stage = "research"
    target: dict[str, Any] = {"stage": stage, "eval_dir": str(run), "batch_dir": str(folder),
                              "packet_dir": str(packet), "fixture_id": fid}
    if stage == "preseleccion":
        target.update(prompt=packet / "encargo_analista_codex_argon.md",
                      instruction_file=packet / "instruccion_analista_cuotas.txt",
                      response=packet / "prefinalistas.json")
    elif stage == "cierre":
        if fid is None:
            raise steps.StepError("LLM_CIERRE_REQUIRES_FIXTURE_ID")
        refresh = _latest_refresh(packet, fid, getattr(args, "refresh_id", None))
        if refresh is None:
            raise steps.StepError(f"NO_REFRESH_FOR_FIXTURE:{fid} (lanza hour-batch-refresh)")
        event = refresh / str(fid)
        target.update(refresh_dir=refresh, cierre_json=refresh / "cierre.json",
                      prompt=event / "revision_final_codex_argon.md",
                      instruction_file=event / f"instruccion_cierre_llm_{fid}.txt",
                      response=event / "resultado_cierre_llm.md")
    elif stage == "research":
        if fid is None:
            raise steps.StepError("LLM_RESEARCH_REQUIRES_FIXTURE_ID")
        requests = sorted((packet / "events" / str(fid) / "research" / "requests").glob("encargo_*.md"))
        if not requests:
            raise steps.StepError(f"NO_RESEARCH_REQUEST_FOR_FIXTURE:{fid} (lanza hour-batch-research)")
        prompt = requests[-1]
        m = re.match(r"encargo_([a-z]+)_(.+)_([a-z]+)\.md$", prompt.name)
        if not m:
            raise steps.StepError(f"RESEARCH_REQUEST_NAME_UNEXPECTED:{prompt.name}")
        provider, eid, mode = m.groups()
        target.update(prompt=prompt, instruction_file=None,
                      attachments=[str(p) for p in prompt.parent.glob(f"insumos_{provider}_{eid}_{mode}.*")],
                      response=prompt.parent.parent / "responses" / f"{provider}_{eid}_{mode}.md")
    else:
        raise steps.StepError(f"LLM_STAGE_UNKNOWN:{stage}")
    if not Path(target["prompt"]).is_file():
        raise steps.StepError(f"LLM_PROMPT_NOT_FOUND:{target['prompt']}")
    return target


def cmd_llm_export(args: argparse.Namespace, steps) -> int:
    target = resolve_llm_target(steps, args)
    prompt = Path(target["prompt"])
    instruction = None
    if target.get("instruction_file") and Path(target["instruction_file"]).is_file():
        instruction = Path(target["instruction_file"]).read_text(encoding="utf-8").strip()
    content = prompt.read_text(encoding="utf-8") if args.content else None
    paths = {k: target[k] for k in ("prompt", "instruction_file", "response", "cierre_json", "refresh_dir")
             if target.get(k)}
    if args.content:
        print(content)  # sin --json: listo para `| pbcopy`
    else:
        _human([f"Etapa: {target['stage']}", f"Encargo: {prompt}",
                *( [f"Instrucción para el agente:\n{instruction}"] if instruction else []),
                f"Guarda la respuesta en: {target['response']}"])
    record("llm-export", "COMPLETED", f"LLM_{target['stage'].upper()}_READY", {}, paths,
           next_action={"command": f"llm-import --eval-dir {target['eval_dir']} --hour {args.hour:%H:%M} "
                                   f"--stage {target['stage']}"
                                   + (f" --fixture-id {target['fixture_id']}" if target['fixture_id'] else "")
                                   + " --file RESPUESTA",
                        "hint": "Pega la respuesta del LLM en un archivo y súbela con llm-import."},
           data={"stage": target["stage"], "fixture_id": target["fixture_id"], "instruction": instruction,
                 "content": content, "attachments": target.get("attachments") or [],
                 "response_exists": Path(target["response"]).is_file()})
    return 0


_HEADER_LINE = re.compile(r"^[a-z_]+:\s*\S.*$")


def _leading_header(text: str) -> str:
    """Bloque inicial de líneas `clave: valor` (cabecera del encargo) hasta la primera línea que no lo es."""
    lines: list[str] = []
    for line in text.lstrip("\ufeff").splitlines():
        if _HEADER_LINE.match(line):
            lines.append(line)
        elif not lines and not line.strip():
            continue
        else:
            break
    return "\n".join(lines) if any(l.startswith("fixture_id:") for l in lines) else ""


def _has_research_header(path: Path) -> bool:
    """El informe trae la cabecera del encargo (con `fixture_id`); una línea suelta como `fuente: DeepSeek` no cuenta."""
    return "fixture_id" in re.findall(r"^([a-z_]+):", _leading_header(path.read_text(encoding="utf-8-sig")), re.M)


def _research_header(dest: Path) -> str:
    """Cabecera de la respuesta esperada: la del archivo actual o, si ya se perdió, la de una copia .bak antigua (ya no se crean)."""
    candidates = [dest, *sorted(dest.parent.glob(dest.name + ".*.bak"), reverse=True)]
    for c in candidates:
        if c.is_file():
            header = _leading_header(c.read_text(encoding="utf-8-sig"))
            if header:
                return header
    return ""


def _research_rejection(body: str, target: dict[str, Any], dest: Path) -> dict[str, str] | None:
    """Motivo por el que el refresh descartaría este informe (mismas reglas), o None si lo aceptaría."""
    from bet_engine.analytics.early_tactical_scout import evaluate_external_reports

    fid = int(target["fixture_id"])
    provider, event_id = dest.stem.split("_")[:2]
    lot = json.loads((Path(target["packet_dir"]) / "lote.json").read_text(encoding="utf-8"))
    row = next((f for f in lot.get("fixtures") or [] if f.get("fixture_id") == fid), {})
    kickoff = row.get("kickoff_utc") or row.get("kickoff_madrid")
    audit = evaluate_external_reports(
        [{"source": provider, "raw_text": body, "discovered": True}],
        fixture_id=fid, event_id=event_id,
        home=str(row.get("home") or ""), away=str(row.get("away") or ""),
        kickoff_utc=datetime.fromisoformat(str(kickoff).replace("Z", "+00:00")) if kickoff else None,
    )
    if audit["accepted"]:
        return None
    reason = (audit["rejected"] or audit["ignored"] or [{}])[0].get("reason") or "SIN_CONTENIDO"
    hints = {
        "IDENTITY_MISMATCH": (
            f"El informe no se ha guardado: no se reconoce como de este partido. Comprueba que has elegido el partido "
            f"correcto y que arriba están, cada uno en su línea, «fixture_id: {fid}» y «event_id: {event_id}»."),
        "POST_KICKOFF_CONTAMINATION": (
            "El informe no se ha guardado: su hora de generación (generated_at_utc) o de corte (analysis_cutoff_utc) "
            "es el inicio del partido o posterior. Deja las horas tal como venían en el encargo."),
        "REPORT_WITHOUT_FINDINGS": "El informe no se ha guardado: solo trae la cabecera, sin contenido.",
    }
    return {"reason": reason, "hint": hints.get(reason, f"El informe no se ha guardado: {reason}.")}


def _research_other_match(body: str, target: dict[str, Any]) -> dict[str, Any] | None:
    """Aviso si el texto habla de otro partido (los IDs no bastan: la cabecera la antepone la propia consola)."""
    from bet_engine.context import research_match_check

    fid = int(target["fixture_id"])
    lot = json.loads((Path(target["packet_dir"]) / "lote.json").read_text(encoding="utf-8"))
    row = next((f for f in lot.get("fixtures") or [] if f.get("fixture_id") == fid), None)
    if not row or not row.get("home") or not row.get("away"):
        return None
    return research_match_check.check_match(body, row, research_match_check.run_fixtures(Path(target["eval_dir"])))


def _saved_contrast(report: Path) -> dict[str, Any] | None:
    """Contraste de un informe ya guardado, sin red ni escritura; None si no se pudo hacer."""
    from bet_engine.context import research_check

    try:
        return research_check.review(report)
    except Exception:  # noqa: BLE001 - es un aviso: nunca rompe batch-list
        return None


def _research_contrast(dest: Path) -> dict[str, Any] | None:
    """Contrasta el informe guardado con la ficha y abre sus enlaces; deja el resultado junto al informe.
    Es un aviso: si falla, el informe queda guardado igual."""
    from bet_engine.context import research_check

    try:
        result = research_check.review(dest, with_links=True)
        research_check.sidecar(dest).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result
    except Exception as exc:  # noqa: BLE001
        print(f"[llm-import] AVISO: no se pudo contrastar el informe con la ficha ({type(exc).__name__}: {exc})")
        return None


def _lineup_scope(args: argparse.Namespace, steps) -> tuple[Path, Path, Path, dict[str, Any] | None, dict[str, Any] | None]:
    """(corrida, lote, paquete, fila del partido, ficha) para subir la alineación de un partido elegido."""
    from prematch_hour_batch import _scope

    _, run, slot, folder = _scope(_scope_args(args), steps, _now(steps, args))
    packet, lot = _latest_packet(folder)
    if packet is None:
        raise steps.StepError(f"BATCH_NOT_PREPARED: lanza antes hour-batch-prepare --hour {slot:%H:%M}")
    row = next((r for r in lot.get("fixtures") or [] if r.get("fixture_id") == args.fixture_id), None)
    if args.fixture_id not in _prefinalist_ids(packet):
        row = None
    dossier_path = packet / "events" / str(args.fixture_id) / "ficha_partido.json"
    dossier = json.loads(dossier_path.read_text(encoding="utf-8")) if dossier_path.is_file() else None
    return run, folder, packet, row, dossier


def _lineup_record(step: str, data: dict[str, Any], ok: bool, paths: dict[str, Any] | None = None) -> int:
    _human([f"Alineación: {data['estado']}", *(f"- {n['texto']}" for n in data["avisos"])])
    codes = [n["codigo"] for n in data["avisos"]]
    record(step, "COMPLETED" if ok else NEEDS_MANUAL, data["estado"] if ok else (codes or [data["estado"]])[0], {},
           paths, data=data)
    return 0


def _not_a_candidate(state: str, fixture_id: int) -> dict[str, Any]:
    return {"estado": state, "fixture_id": fixture_id, "avisos": [{
        "codigo": "PARTIDO_SIN_CANDIDATO", "texto": "Este partido no está entre los elegidos del lote."}]}


def cmd_xi_read(args: argparse.Namespace, steps) -> int:
    """Lee la captura o el texto de la alineación y devuelve los 11 y 11 para revisarlos. No guarda nada."""
    from bet_engine.context import lineup_upload

    *_, row, dossier = _lineup_scope(args, steps)
    if row is None:
        return _lineup_record("xi-read", _not_a_candidate("NO_VALE", args.fixture_id), False)
    data = lineup_upload.read_upload(row=row, dossier=dossier, images=[p.expanduser().resolve() for p in args.image],
                                     text_file=args.text_file and args.text_file.expanduser().resolve(),
                                     now=_now(steps, args))
    return _lineup_record("xi-read", data, data["estado"] == "LISTO")


def cmd_xi_confirm(args: argparse.Namespace, steps) -> int:
    """Guarda el once que el usuario ha revisado y devuelve el refresh que hay que lanzar."""
    from bet_engine.context import lineup_upload

    run, _, packet, row, dossier = _lineup_scope(args, steps)
    if row is None:
        return _lineup_record("xi-confirm", _not_a_candidate("NO_GUARDADA", args.fixture_id), False)
    try:
        doc = json.loads(args.file.expanduser().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        doc = None
    data = lineup_upload.confirm_upload(
        packet=packet, row=row, dossier=dossier, doc=doc, images=[p.expanduser().resolve() for p in args.image],
        text_file=args.text_file and args.text_file.expanduser().resolve(), now=_now(steps, args))
    saved = data.pop("archivo", None)
    if saved:
        data["siguiente"] = {"command": "hour-batch-refresh", "args": [
            "--eval-dir", str(run), "--hour", f"{args.hour:%H:%M}", *(["--date", args.date] if args.date else []),
            "--shortlist", str(packet / "prefinalistas.json"), "--fixture-id", str(args.fixture_id),
            "--lineup-mode", "xi-confirmado", "--manual-lineups-json", saved, "--confirm-external"]}
    return _lineup_record("xi-confirm", data, bool(saved), {"lineup": saved})


def _install_file(source: Path, dest: Path) -> None:
    """Copia `source` a `dest` sobrescribiendo la respuesta anterior, sin dejar copias `.bak` (decisión del usuario, 2026-12-09)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if source.resolve() != dest.resolve():
        shutil.copyfile(source, dest)


def cmd_llm_import(args: argparse.Namespace, steps) -> int:
    source = args.file.expanduser().resolve()
    if not source.is_file():
        raise steps.StepError(f"LLM_IMPORT_FILE_NOT_FOUND:{source}")
    target = resolve_llm_target(steps, args)
    stage = target["stage"]
    dest = Path(target["response"])
    paths: dict[str, Any] = {"response": dest}

    if stage == "preseleccion":
        try:
            doc = json.loads(source.read_text(encoding="utf-8-sig"))
        except ValueError as exc:
            print(f"INVALIDO_FORMATO prefinalistas no es JSON válido: {exc}")
            record("llm-import", NEEDS_MANUAL, "INVALIDO_FORMATO", {}, {"file": source},
                   next_action={"command": "llm-import … --file RESPUESTA_CORREGIDA",
                                "hint": "La respuesta debe ser el JSON de prefinalistas."},
                   data={"stage": stage, "validation": str(exc)})
            return 0
        if not isinstance(doc, dict) or not isinstance(doc.get("candidates"), list):
            print("INVALIDO_FORMATO prefinalistas sin lista `candidates`")
            record("llm-import", NEEDS_MANUAL, "INVALIDO_FORMATO", {}, {"file": source},
                   next_action={"command": "llm-import … --file RESPUESTA_CORREGIDA",
                                "hint": "El JSON de prefinalistas necesita la clave `candidates` (lista)."},
                   data={"stage": stage, "validation": "MISSING_CANDIDATES_LIST"})
            return 0
        _install_file(source, dest)
        from bet_engine.analytics import analyst_mark

        # Lo importado por la consola es una respuesta pegada: el entorno del proceso no dice quién la escribió.
        analyst, analyst_origin = analyst_mark.stamp_file(dest, chosen=getattr(args, "analyst", None),
                                                          use_environment=False)
        print(f"[llm-import] prefinalistas guardados en {dest} ({len(doc['candidates'])} candidatos) · "
              f"analista: {analyst} ({analyst_origin})")
        if analyst == analyst_mark.UNDECLARED:
            print("[llm-import] AVISO laguna: sin analista; vuelve a importar con --analyst "
                  "gemini_carbon|deepseek_api|claude_code")
        record("llm-import", "COMPLETED", "PREFINALISTAS_IMPORTED",
               {"candidates": len(doc["candidates"]), "analista": analyst},
               paths,
               next_action={"command": f"hour-batch-research --eval-dir {target['eval_dir']} --hour {args.hour:%H:%M} "
                                       f"--shortlist {dest}",
                            "hint": "Prepara la investigación o pasa directamente a hour-batch-schedule/refresh."},
               data={"stage": stage, "analista": analyst, "analista_origen": analyst_origin})
        return 0

    if stage == "research":
        from bet_engine.analytics import research_text

        from bet_engine.context.research_parser import normalize_identity_header

        header = _research_header(dest)
        body = normalize_identity_header(source.read_text(encoding="utf-8-sig"))
        if header and "fixture_id" not in re.findall(r"^([a-z_]+):", _leading_header(body), re.M):
            # El informe pegado no trae la cabecera del encargo: se antepone la del archivo que sustituye.
            body = header + "\n\n" + body.lstrip("\n")
        # Solo texto: fuera las imágenes (Gemini las incrusta en base64 y pueden ser el 90 % del archivo).
        body, removed = research_text.strip_images(body)
        # Enlaces que el copiado del chat estropea (negritas dentro de la dirección, dirección duplicada).
        body, links_fixed = research_text.clean_links(body)
        # Fuente real: la que indique el usuario/la consola; si no, la que declare el propio informe.
        declared = research_text.declared_source(body)
        chosen = getattr(args, "source", None)
        real_source = research_text.normalize_source(chosen) if chosen else (declared or research_text.SOURCE_UNDECLARED)
        body = research_text.set_source_header(body, real_source)
        rejection = _research_rejection(body, target, dest)
        if rejection:
            # No se guarda: el refresh lo descartaría y el cierre se haría sin el research sin que nadie lo vea.
            print(f"INFORME_NO_ACEPTADO {rejection['reason']}: {rejection['hint']}")
            record("llm-import", NEEDS_MANUAL, "INFORME_NO_ACEPTADO", {}, {"file": source},
                   next_action={"command": "llm-import … --file INFORME_CORREGIDO", "hint": rejection["hint"]},
                   data={"stage": stage, "validation": rejection["reason"]})
            return 0
        other = _research_other_match(body, target)
        if other and not getattr(args, "confirmar_partido", False):
            seems = f"parece de {other['parece']}" if other["parece"] else "no parece de este partido"
            hint = (f"Has elegido {other['esperado']}, pero el informe {seems}. No se ha guardado: "
                    "comprueba el partido y el texto, o confirma que es correcto.")
            print(f"INFORME_DE_OTRO_PARTIDO {hint}")
            record("llm-import", NEEDS_MANUAL, "INFORME_DE_OTRO_PARTIDO", {}, {"file": source},
                   next_action={"command": "llm-import … --confirmar-partido", "hint": hint},
                   data={"stage": stage, "validation": "EQUIPOS_NO_COINCIDEN", "aviso_partido": other})
            return 0
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(body, encoding="utf-8")
        print(f"[llm-import] informe de research guardado en {dest} · fuente: {real_source}"
              + (f" · {removed['imagenes']} imágenes quitadas ({removed['caracteres']} caracteres)" if removed["imagenes"] else "")
              + (f" · {links_fixed} enlaces reparados" if links_fixed else ""))
        checked = _research_contrast(dest)
        if checked:
            print(f"[llm-import] contraste con la ficha: {checked['semaforo']}")
            for notice in checked["avisos"]:
                print(f"  - [{notice['nivel']}] {notice['detalle']}")
        record("llm-import", "COMPLETED", "RESEARCH_IMPORTED", {"fuente_real": real_source, **removed}, paths,
               data={"stage": stage, "fuente_real": real_source, "imagenes_quitadas": removed["imagenes"],
                     "enlaces_reparados": links_fixed,
                     "aviso_partido": other, "revision": checked})
        return 0

    # cierre: copiar y validar con la comprobación existente (check-cierre-decision).
    _install_file(source, dest)
    check_argv = ["check-cierre-decision", "--response", str(dest), "--fixture-id", str(args.fixture_id),
                  "--analyst-sin-entorno"]
    if getattr(args, "analyst", None):
        check_argv += ["--analyst", str(args.analyst)]
    if getattr(args, "db", None):
        check_argv += ["--db", str(args.db)]
    cierre_json = target.get("cierre_json")
    if cierre_json and Path(cierre_json).is_file():
        check_argv += ["--cierre-json", str(cierre_json)]
        paths["cierre_json"] = cierre_json
    check_args = steps.build_parser().parse_args(check_argv)
    check_args.command = "check-cierre-decision"
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        rc = int(check_args.func(check_args) or 0)
    verdict = buffer.getvalue().strip()
    print(verdict)
    from bet_engine.analytics import analyst_mark

    analyst, analyst_origin = analyst_mark.markdown_file_mark(dest)
    analyst, analyst_origin = analyst or analyst_mark.UNDECLARED, analyst_origin or analyst_mark.ORIGIN_UNDECLARED
    if rc != 0:
        record("llm-import", NEEDS_MANUAL, verdict.split(" ")[0] if verdict else "INVALIDO_FORMATO", {}, paths,
               next_action={"command": "llm-import … --file RESPUESTA_CORREGIDA",
                            "hint": "La respuesta se guardó pero no valida: corrige el bloque JSON final y vuelve a importarla."},
               data={"stage": stage, "check_exit_code": rc, "check_output": verdict,
                     "analista": analyst, "analista_origen": analyst_origin})
        return 0
    m = re.search(r"decision=(\S+)", verdict)
    record("llm-import", "COMPLETED", "CIERRE_VALIDADO", {"analista": analyst}, paths,
           data={"stage": stage, "check_exit_code": rc, "check_output": verdict,
                 "decision": m.group(1) if m else None, "analista": analyst, "analista_origen": analyst_origin})
    return 0


# ─────────────────────────────── parsers ───────────────────────────────

def add_parsers(sub, common: argparse.ArgumentParser, steps) -> None:
    """Registra los subcomandos de la consola en el parser de prematch_steps."""
    import discover_fixtures as df
    import filter_major_leagues as fml

    root_default = Path(steps.__file__).resolve().parent

    p_day = sub.add_parser("day-run", parents=[common],
                           help="Fase 1 idempotente: discover → filter → bwin-scan → stats-fetch → patterns")
    p_day.add_argument("--confirm-external", action="store_true", help="Autorizar API-Football y Bwin")
    p_day.add_argument("--policy", choices=fml.VALID_POLICIES, default=steps.DEFAULT_POLICY)
    p_day.add_argument("--allow-review", action="store_true",
                       help="Seguir aunque haya competiciones en REVIEW (quedan fuera)")
    p_day.add_argument("--allow-bwin-pending", action="store_true",
                       help="Seguir aunque haya partidos sin vínculo Bwin (quedan fuera)")
    p_day.add_argument("--min-lead", type=int, default=steps.PHASE1_INITIAL_LEAD_MINUTES,
                       help="Margen del listado final ranking_fase1.md (45 por defecto)")
    p_day.set_defaults(func=lambda a: cmd_day_run(a, steps))

    p_bl = sub.add_parser("batch-list", help="Lotes por hora de una corrida y su estado (sin red)")
    p_bl.add_argument("--root", type=Path, default=root_default)
    p_bl.add_argument("--eval-dir", required=True, type=Path)
    p_bl.add_argument("--asof", help="Hora de referencia ISO-8601 con offset (pruebas/replay)")
    p_bl.set_defaults(func=lambda a: cmd_batch_list(a, steps), start=None, end=None, window=None, date=None)

    p_lm = sub.add_parser("league-maintenance",
                          help="Mantenimiento del registro: cada competición con su cobertura en la casa (sin red)")
    p_lm.add_argument("--root", type=Path, default=root_default)
    p_lm.add_argument("--estado", choices=("todas", "activas", "descartadas", "sugeridas"), default="todas")
    p_lm.add_argument("--verbose", action="store_true", help="Listar también las que están bien")
    p_lm.set_defaults(func=lambda a: cmd_league_maintenance(a, steps), start=None, end=None, window=None)

    p_la = sub.add_parser("league-maintenance-apply",
                          help="Descartar, reactivar o conservar competiciones del registro")
    p_la.add_argument("--root", type=Path, default=root_default)
    p_la.add_argument("--action", choices=("descartar", "reactivar", "conservar"), required=True)
    p_la.add_argument("--league-id", type=int, nargs="+", required=True)
    p_la.add_argument("--evidence", default="", help="Motivo (obligatorio al descartar; nota al conservar)")
    p_la.add_argument("--tier", choices=("1", "2", "cup", "amistoso"), default=None,
                      help="Solo al reactivar una descartada que no guardó sus entradas originales")
    p_la.add_argument("--season", type=int, default=None)
    p_la.set_defaults(func=lambda a: cmd_league_maintenance_apply(a, steps), start=None, end=None, window=None)

    p_pk = sub.add_parser("picks-list", help="Picks del ledger por partido y tipo (solo lectura)")
    p_pk.add_argument("--root", type=Path, default=root_default)
    p_pk.add_argument("--db", type=Path, default=None, help="Ledger (por defecto outputs/ledger/ledger.sqlite)")
    p_pk.add_argument("--date", help="Último día Madrid YYYY-MM-DD (por defecto hoy)")
    p_pk.add_argument("--days", type=int, default=1, help="Días hacia atrás contando --date (1 = solo ese día)")
    p_pk.add_argument("--all-dates", action="store_true", help="Sin filtro de fecha")
    p_pk.add_argument("--packet", help="Solo un lote (packet_id)")
    p_pk.add_argument("--fixture-id", type=int)
    p_pk.add_argument("--history", action="store_true", help="Mostrar también cierres anteriores en la salida humana")
    p_pk.set_defaults(func=lambda a: cmd_picks_list(a, steps), start=None, end=None, window=None)

    p_rs = sub.add_parser("results-settle",
                          help="Marcadores finales (API-Football con --confirm-external) y liquidación del ledger")
    p_rs.add_argument("--root", type=Path, default=root_default)
    p_rs.add_argument("--db", type=Path, default=None, help="Ledger (por defecto outputs/ledger/ledger.sqlite)")
    p_rs.add_argument("--confirm-external", action="store_true", help="Autorizar la consulta a API-Football")
    p_rs.add_argument("--max-api-calls", type=int, default=10, help="Tope de llamadas (20 partidos por llamada)")
    p_rs.add_argument("--date", help="Pedir solo los marcadores de los partidos con picks hasta este día Madrid")
    p_rs.add_argument("--days", type=int, default=1, help="Días hacia atrás contando --date (con --date)")
    p_rs.set_defaults(func=lambda a: cmd_results_settle(a, steps), start=None, end=None, window=None)

    for name, helptext, func in (
            ("xi-read", "Leer la captura o el texto de una alineación, sin guardar nada", cmd_xi_read),
            ("xi-confirm", "Guardar la alineación revisada por el usuario para un partido", cmd_xi_confirm)):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--root", type=Path, default=root_default)
        p.add_argument("--eval-dir", required=True, type=Path)
        p.add_argument("--hour", required=True, type=df.parse_hour, help="Hora del lote, HH:00 Madrid")
        p.add_argument("--date", help="Fecha Madrid del lote si hace falta desambiguar")
        p.add_argument("--fixture-id", required=True, type=int)
        p.add_argument("--image", type=Path, action="append", default=[], help="Captura; opción repetible")
        p.add_argument("--text-file", type=Path, help="Texto pegado de la alineación")
        p.add_argument("--asof", help="Hora de referencia ISO-8601 con offset (pruebas/replay)")
        if name == "xi-confirm":
            p.add_argument("--file", required=True, type=Path, help="JSON con los 11 y 11 revisados")
        p.set_defaults(func=lambda a, run=func: run(a, steps), start=None, end=None, window=None)

    for name, helptext in (("llm-export", "Encargo del LLM listo para copiar (preselección, research o cierre)"),
                           ("llm-import", "Guardar la respuesta del LLM en su ruta y validarla")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--root", type=Path, default=root_default)
        p.add_argument("--eval-dir", required=True, type=Path)
        p.add_argument("--hour", required=True, type=df.parse_hour, help="Hora del lote, HH:00 Madrid")
        p.add_argument("--date", help="Fecha Madrid del lote si hace falta desambiguar")
        p.add_argument("--fixture-id", type=int, help="Fixture (obligatorio en research y cierre)")
        p.add_argument("--stage", choices=("auto", "preseleccion", "research", "cierre"), default="auto")
        p.add_argument("--refresh-id", help="Carpeta de refresh concreta (por defecto la más reciente)")
        p.add_argument("--asof", help="Hora de referencia ISO-8601 con offset (pruebas/replay)")
        if name == "llm-export":
            p.add_argument("--content", action="store_true", help="Incluir el texto completo del encargo")
            p.set_defaults(func=lambda a: cmd_llm_export(a, steps))
        else:
            p.add_argument("--file", required=True, type=Path, help="Archivo con la respuesta del LLM")
            p.add_argument("--source", default=None,
                           help="Fuente real del informe de research (gemini, perplexity, deepseek...). "
                                "Si falta, se lee `fuente:` de la cabecera del informe; si tampoco está, `no_declarada`.")
            p.add_argument("--confirmar-partido", action="store_true",
                           help="Guardar el informe de research aunque sus equipos no parezcan los del partido elegido")
            p.add_argument("--analyst", default=None,
                           help="Quién analizó la preselección o el cierre: gemini_carbon, deepseek_api o claude_code "
                                "(selector de la consola). Si falta, manda lo que declare la respuesta (`analista`); "
                                "si tampoco, queda `no_declarado` y se avisa.")
            p.add_argument("--db", type=Path, default=None,
                           help="Ledger para check-cierre-decision (por defecto outputs/ledger/ledger.sqlite)")
            p.set_defaults(func=lambda a: cmd_llm_import(a, steps))
        p.set_defaults(start=None, end=None, window=None)
