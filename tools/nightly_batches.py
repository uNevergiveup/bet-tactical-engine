#!/usr/bin/env python3
"""Orquestador nocturno de lotes horarios (local, IP residencial).

Flujo:
  1. Adquiere lock exclusivo (outputs/logs/nightly/.nightly_batches.lock) para evitar
     solapes entre ejecución manual y launchd.
  2. Activa `caffeinate -i -m -s -w <pid>` en macOS: mantiene CPU, disco y red
     despiertos, pero PERMITE apagar la pantalla / monitor externo.
  3. Busca la primera corrida del día con `phase1-list --first-run --date <hoy> --show-run`.
     Si no existe, no crea nada ni gasta cuota.
  4. Revisa curado: `ranking_fase1.md`, `fixtures_major.json` (`review`) y
     `pending_manual_bwin_queue.json`. Si quedan pendientes, los registra y sigue
     solo con partidos `VERIFIED`.
  5. Paso previo Pinnacle / The Odds API (por defecto activo):
     ingiere metadatos de la corrida en `ledger.sqlite` (solo en modo real) y lanza
     `tools/odds_api_cli.py capture --fixture-ids <csv> --confirm-external --max-credits <N>`.
     Usar `--fixture-ids` evita que `--stage early` (T-48h..T-20h) devuelva 0 partidos
     de madrugada para la jornada del mismo día.
  6. Bucle anti-solapamiento de lotes:
     en cada iteración vuelve a consultar `batch-list --eval-dir RUN --json` (así
     los tramos de 2 h y el bloque 23:00–03:00 quedan marcados `CUBIERTO_POR_LOTE`
     y nunca se preparan dos veces), verifica margen mínimo antes del primer kickoff
     (`--min-lead`, 45 min por defecto) y tope acumulado de API-Football
     (`--max-api-calls`, 7000 por defecto), lanza `hour-batch-prepare`, y espera
     una pausa corta antes del siguiente lote. La pausa es de 3 min (`PAUSE_BETWEEN_BATCHES`):
     el siguiente lote nunca empieza hasta que termina el anterior. `--pause-minutes` es solo el TOPE.
  6b. Al terminar los lotes reintenta UNA vez los partidos que quedaron en `ERROR_REINTENTABLE`
     (captura de cuotas nueva + `hour-batch-prepare --into-packet`), salvo `--no-auto-retry`.
  6c. El RESUMEN FINAL lista los partidos sin cuotas (con motivo y si el reintento los arregló)
     y los partidos sin enlace con la casa. Un fallo de partido nunca detiene la noche.
  7. Guarda un resumen en `outputs/logs/nightly/` y muestra notificación nativa macOS.

Uso rápido:
  tools/nightly_batches.sh --dry-run
  tools/nightly_batches.sh --date 2026-12-21 --dry-run
  tools/nightly_batches.sh --pause-minutes 60 --max-api-calls 7000 --odds-max-credits 30
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TZ = ZoneInfo("Europe/Madrid")
PYTHON = ROOT / ".venv" / "bin" / "python"
PREMATCH_STEPS = ROOT / "prematch_steps.py"
ODDS_CLI = ROOT / "tools" / "odds_api_cli.py"
ODDS_CFG_PATH = ROOT / "config" / "odds_api.json"
LOG_ROOT = ROOT / "outputs" / "logs" / "nightly"
LOCK_FILE = LOG_ROOT / ".nightly_batches.lock"
STATE_FILE = LOG_ROOT / "estado.json"  # último resultado, para la consola

# Espejo de las constantes en prematch_hour_batch.py
DEEP_API_CALLS_PER_FIXTURE = 12
HALF_STATS_CALLS_PER_FIXTURE = 20
HALF_STATS_SETTLE_CALLS = 10
PLAYER_HISTORY_CALLS_PER_FIXTURE = 2


class Logger:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = path.open("a", encoding="utf-8")

    def log(self, msg: str = "") -> None:
        ts = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] {msg}" if msg else ""
        print(line, flush=True)
        self._fh.write(line + "\n")
        self._fh.flush()

    def write_raw(self, text: str) -> None:
        sys.stdout.write(text)
        sys.stdout.flush()
        self._fh.write(text)
        self._fh.flush()

    def close(self) -> None:
        self._fh.close()


def _notify_macos(title: str, message: str) -> None:
    if sys.platform != "darwin":
        return
    try:
        safe_title = title.replace('"', "'")
        safe_msg = message.replace('"', "'")
        subprocess.run(
            ["osascript", "-e", f'display notification "{safe_msg}" with title "{safe_title}"'],
            check=False,
            capture_output=True,
            timeout=10,
        )
    except Exception:
        pass


# Resultados que no necesitan nada del usuario; cualquier otro lleva aviso (auditoría, 2026-12-25: dos noches
# terminaron sin preparar nada y solo constaba en el registro).
QUIET_RESULTS = {"OK", "SIN_LOTES_ABIERTOS"}


def _finish(result: str, detail: str, *, day: str, run_dir: Path | None = None, dry_run: bool = False,
            extra: dict[str, Any] | None = None, state_file: Path | None = None) -> dict[str, Any]:
    """Guarda cómo terminó la noche en `estado.json` y, si algo quedó sin hacer, muestra el aviso de macOS."""
    state = {"fecha": day, "terminado_madrid": datetime.now(TZ).isoformat(timespec="seconds"), "resultado": result,
             "detalle": detail, "requiere_atencion": result not in QUIET_RESULTS,
             "corrida": run_dir.name if run_dir else None, **(extra or {})}
    if dry_run:
        return state
    path = state_file or STATE_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        print(f"AVISO: no se pudo guardar {path}: {exc}", flush=True)
    if state["requiere_atencion"]:
        _notify_macos("Lotes nocturnos: revisa la consola", detail)
    return state


def _start_caffeinate(logger: Logger) -> subprocess.Popen[bytes] | None:
    if sys.platform != "darwin":
        return None
    try:
        # -i: evita reposo por inactividad | -m: evita reposo del disco | -s: evita reposo en AC
        # NO usamos -d para que la pantalla / monitor externo SÍ puedan entrar en reposo.
        proc = subprocess.Popen(
            ["/usr/bin/caffeinate", "-i", "-m", "-s", "-w", str(os.getpid())],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        logger.log(f"caffeinate activo (PID {proc.pid}): CPU/red despiertos, pantalla libre para apagarse.")
        return proc
    except Exception as exc:
        logger.log(f"WARN: no se pudo lanzar caffeinate: {exc}")
        return None


def _run_json_cmd(cmd: list[str]) -> tuple[int, dict[str, Any] | None, str]:
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    combined = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
    payload = None
    for line in reversed((proc.stdout or "").splitlines()):
        stripped = line.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                payload = json.loads(stripped)
                break
            except ValueError:
                continue
    return proc.returncode, payload, combined


def _find_first_run(day_str: str) -> tuple[Path | None, str]:
    cmd = [str(PYTHON), str(PREMATCH_STEPS), "phase1-list", "--first-run", "--date", day_str, "--show-run"]
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        return None, detail
    for line in reversed((proc.stdout or "").splitlines()):
        candidate = line.strip()
        if candidate and Path(candidate).is_dir():
            return Path(candidate).resolve(), ""
    return None, (proc.stdout or proc.stderr or "").strip()


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _check_curation(run_dir: Path, logger: Logger) -> dict[str, Any]:
    ranking_path = run_dir / "ranking_fase1.md"
    major = _read_json(run_dir / "fixtures_major.json")
    queue = _read_json(run_dir / "prospective_trial" / "bwin" / "pending_manual_bwin_queue.json")
    casa = _read_json(run_dir / "casa.json").get("casa", "desconocida")

    review_count = len(major.get("review") or [])
    q_counts = queue.get("counts") or {}
    verified_count = int(q_counts.get("verified") or 0)
    bwin_pending = (
        int(q_counts.get("pending_manual") or 0)
        + int(q_counts.get("incomplete_search") or 0)
        + int(q_counts.get("conflict") or 0)
    )
    ranking_exists = ranking_path.is_file()

    logger.log(
        f"Corrida: {run_dir.name} | casa={casa} | ranking_fase1.md={'OK' if ranking_exists else 'FALTA'} | "
        f"review={review_count} | bwin_verificados={verified_count} | bwin_pendientes={bwin_pending}"
    )
    if not ranking_exists:
        logger.log("AVISO: falta ranking_fase1.md (la corrida puede no haber terminado fase 1).")
    if review_count > 0:
        logger.log(f"AVISO: quedan {review_count} competiciones/partidos en REVIEW; se omiten y se sigue con VERIFIED.")
    if bwin_pending > 0:
        logger.log(f"AVISO: quedan {bwin_pending} partidos pendientes/conflicto en cola casa; se omiten y se sigue con VERIFIED.")

    return {
        "casa": casa,
        "ranking_exists": ranking_exists,
        "review_count": review_count,
        "verified_count": verified_count,
        "bwin_pending": bwin_pending,
        "verified_fixture_ids": [int(r["fixture_id"]) for r in (queue.get("verified") or []) if r.get("fixture_id")],
    }


def _fetch_batches(run_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    cmd = [str(PYTHON), str(PREMATCH_STEPS), "batch-list", "--eval-dir", str(run_dir), "--json"]
    rc, payload, raw = _run_json_cmd(cmd)
    if rc != 0 or not payload or not payload.get("ok"):
        return [], [], raw.strip() or f"batch-list exit={rc}"
    data = payload.get("data") or {}
    return list(data.get("batches") or []), list(data.get("hidden_batches") or []), ""


def _count_api_calls_in_packet(packet_dir: Path | None) -> int:
    if not packet_dir or not packet_dir.is_dir():
        return 0
    total = 0
    for name in ("api_ficha_partido.jsonl", "api_estadisticas_mitad.jsonl"):
        jp = packet_dir / name
        if not jp.is_file():
            continue
        try:
            with jp.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"HTTP_ATTEMPT_RESERVED"' in line:
                        total += 1
        except OSError:
            continue
    return total


def _latest_packet_dir(folder_str: str | None) -> Path | None:
    if not folder_str:
        return None
    packets = Path(folder_str) / "packets"
    if not packets.is_dir():
        return None
    dirs = [d for d in packets.iterdir() if d.is_dir()]
    if not dirs:
        return None
    return max(dirs, key=lambda d: d.stat().st_mtime)


PAUSE_BETWEEN_BATCHES = 3  # minutos fijos: cada lote ya espera a que termine el anterior
RETRYABLE_STATUSES = {"ERROR_REINTENTABLE", "CAPTURA_PENDIENTE"}


def _pause_minutes(cap: int) -> int:
    """Respiro corto entre lotes (decisión del usuario, 2026-12-24; antes 5–60 min según el tamaño).
    Los lotes van en serie, así que la espera larga no evitaba ningún solape. Nunca supera el tope
    (`--pause-minutes`); con tope 0 no hay pausa."""
    return max(0, min(PAUSE_BETWEEN_BATCHES, cap))


def _packet_fixture_issues(packet_dir: Path | None) -> list[dict[str, Any]]:
    """Partidos del `lote.json` sin cuotas utilizables (`ERROR_REINTENTABLE`, `NO_DISPONIBLE_BWIN`,
    `CAPTURA_PENDIENTE`) con el motivo del motor."""
    if not packet_dir:
        return []
    try:
        doc = json.loads((packet_dir / "lote.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    out = []
    for f in doc.get("fixtures") or []:
        status = f.get("status")
        if status in RETRYABLE_STATUSES or status == "NO_DISPONIBLE_BWIN":
            out.append({
                "fixture_id": f.get("fixture_id"), "home": f.get("home"), "away": f.get("away"),
                "kickoff_madrid": f.get("kickoff_madrid"), "status": status,
                "reason": str(f.get("reason") or "").split(":/")[0][:120],
                "packet_id": doc.get("packet_id") or packet_dir.name,
            })
    return out


def _retry_failed_fixtures(
    run_dir: Path, failures: list[dict[str, Any]], logger: "Logger", skip_settle_scores: bool,
) -> dict[int, str]:
    """Un único reintento por partido: captura de cuotas nueva y, si va bien, `hour-batch-prepare
    --into-packet` (los demás partidos del lote no se tocan). Un fallo aquí nunca detiene la noche.
    Devuelve el estado final por `fixture_id`."""
    result: dict[int, str] = {}
    for item in failures:
        if item["status"] not in RETRYABLE_STATUSES:
            continue
        fid = int(item["fixture_id"])
        label = f"{item['home']} – {item['away']} ({fid})"
        try:
            kickoff = datetime.fromisoformat(str(item["kickoff_madrid"]))
            if kickoff <= datetime.now(TZ):
                result[fid] = "YA_EMPEZO"
                logger.log(f"Reintento omitido: {label} ya empezó.")
                continue
            logger.log(f"Reintento automático de {label}: captura de cuotas nueva...")
            cap = subprocess.run(
                [str(PYTHON), str(PREMATCH_STEPS), "odds-capture", "--eval-dir", str(run_dir),
                 "--fixture-id", str(fid), "--confirm-external"],
                cwd=str(ROOT), capture_output=True, text=True,
            )
            if cap.returncode != 0:
                result[fid] = "SIGUE_SIN_CUOTAS"
                logger.log(f"  La captura volvió a fallar (exit {cap.returncode}).")
                continue
            cmd = [str(PYTHON), str(PREMATCH_STEPS), "hour-batch-prepare", "--eval-dir", str(run_dir),
                   "--hour", str(item["hour"]), "--date", str(item["date"]), "--confirm-external",
                   "--fixture-id", str(fid), "--into-packet", str(item["packet_id"]),
                   "--deep-api-calls", str(DEEP_API_CALLS_PER_FIXTURE),
                   "--half-stats-calls", str(HALF_STATS_CALLS_PER_FIXTURE)]
            if skip_settle_scores:
                cmd.append("--skip-settle-scores")
            prep = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
            fresh = {x["fixture_id"]: x for x in _packet_fixture_issues(item["packet_dir"])}
            still_bad = fid in fresh and fresh[fid]["status"] != "NO_DISPONIBLE_BWIN"
            ok = prep.returncode == 0 and not still_bad
            result[fid] = "RECUPERADO" if ok else "SIGUE_SIN_CUOTAS"
            logger.log(f"  {'Recuperado: ya está en el lote.' if ok else 'Sigue sin cuotas tras el reintento.'}")
        except Exception as exc:  # noqa: BLE001 - nada de esto debe parar el orquestador
            result[fid] = "SIGUE_SIN_CUOTAS"
            logger.log(f"  Error inesperado reintentando {label}: {exc}")
    return result


def _unlinked_upcoming(run_dir: Path) -> list[dict[str, Any]]:
    """Partidos de la cola de la Fase 1 sin enlace verificado que todavía no han empezado."""
    doc = _read_json(run_dir / "prospective_trial" / "bwin" / "pending_manual_bwin_queue.json")
    # Partidos que el usuario saltó en la consola («Curar enlaces» / Fase 1): ya están decididos.
    skipped = {int(x) for x in (_read_json(run_dir / "saltados_consola.json").get("fixture") or []) if str(x).lstrip("-").isdigit()}
    now = datetime.now(TZ)
    out, seen = [], set()
    for key in ("pending_manual", "incomplete_search", "conflicts"):
        rows = doc.get(key)
        for r in rows if isinstance(rows, list) else []:
            try:
                if datetime.fromisoformat(str(r.get("kickoff_madrid"))) <= now:
                    continue
            except ValueError:
                pass
            fid = r.get("fixture_id")
            if fid in seen or fid in skipped:
                continue
            seen.add(fid)
            out.append(r)
    return out


def _plan_odds_api_offline(run_dir: Path, fixture_ids: list[int]) -> dict[str, Any]:
    from bet_engine.ledger import external_odds, store

    cfg = _read_json(ODDS_CFG_PATH)
    mapping = {int(k): v for k, v in (cfg.get("league_to_sport_key") or {}).items()}
    cost_per_league = len(cfg.get("markets") or []) or 2
    major = _read_json(run_dir / "fixtures_major.json")
    wanted = set(fixture_ids)
    by_league: dict[int, list[dict[str, Any]]] = {}
    for item in major.get("fixtures") or []:
        fid = item.get("fixture_id")
        if fid in wanted and item.get("league_id") is not None:
            by_league.setdefault(int(item["league_id"]), []).append(item)

    mapped, unmapped = [], []
    for lid, items in sorted(by_league.items(), key=lambda kv: -len(kv[1])):
        name = items[0].get("league") or str(lid)
        if lid in mapping:
            mapped.append({"league_id": lid, "league": name, "sport_key": mapping[lid],
                           "fixtures": len(items), "cost": cost_per_league})
        else:
            unmapped.append({"league_id": lid, "league": name, "fixtures": len(items)})

    budget = {}
    try:
        db = store.default_db_path(ROOT)
        budget = external_odds.budget_status(db, cfg, now=datetime.now(TZ))
    except Exception:
        budget = {}

    return {
        "mapped": mapped,
        "unmapped": unmapped,
        "estimated_cost": sum(x["cost"] for x in mapped),
        "cost_per_league": cost_per_league,
        "budget": budget,
    }


def _run_odds_capture(
    run_dir: Path,
    fixture_ids: list[int],
    max_credits: int,
    dry_run: bool,
    logger: Logger,
) -> dict[str, Any]:
    if not fixture_ids:
        logger.log("Odds API: sin partidos verificados abiertos, se omite.")
        return {"status": "SKIPPED", "reason": "no_fixtures"}

    plan = _plan_odds_api_offline(run_dir, fixture_ids)
    b = plan.get("budget") or {}
    logger.log(
        f"Odds API (Pinnacle): {len(plan['mapped'])} ligas mapeadas "
        f"(coste estimado {plan['estimated_cost']} créd., tope script {max_credits}) | "
        f"sin mapeo: {len(plan['unmapped'])} | "
        f"presupuesto actual mes {b.get('month_spent', '?')}/{b.get('month_cap', '?')}, "
        f"hoy UTC {b.get('day_spent', '?')}/{b.get('day_cap', '?')}, "
        f"quedan API {b.get('api_remaining', '?')}"
    )
    for item in plan["mapped"]:
        logger.log(f"  - {item['league']} ({item['sport_key']}): {item['fixtures']} part. · {item['cost']} créd.")
    if plan["unmapped"]:
        names = ", ".join(f"{u['league']} ({u['fixtures']})" for u in plan["unmapped"])
        logger.log(f"  - Sin mapeo en odds_api.json: {names}")

    if not plan["mapped"]:
        logger.log("Odds API: ninguna liga mapeada hoy, se omite llamada.")
        return {"status": "SKIPPED", "reason": "no_mapped_leagues"}

    if dry_run:
        logger.log("[DRY-RUN] Se omite ingesta en ledger y llamada a tools/odds_api_cli.py capture.")
        return {"status": "DRY_RUN", "estimated_cost": plan["estimated_cost"]}

    from bet_engine.ledger import store, sync

    db_path = store.default_db_path(ROOT)
    ing = sync.ingest_run_metadata(run_dir, db_path)
    logger.log(
        f"Odds API: metadatos ingeridos en ledger (runs={ing['runs_upserted']}, "
        f"ins={ing['fixtures_inserted']}, upd={ing['fixtures_updated']})."
    )
    cmd = [
        str(PYTHON),
        str(ODDS_CLI),
        "capture",
        "--fixture-ids",
        ",".join(str(x) for x in sorted(set(fixture_ids))),
        "--confirm-external",
        "--max-credits",
        str(max_credits),
    ]
    logger.log("Ejecutando: " + " ".join(cmd))
    proc = subprocess.Popen(
        cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        logger.write_raw("  " + line)
    rc = proc.wait()
    if rc != 0:
        logger.log(f"WARN: Odds API capture devolvió código {rc}; se continúa con los lotes.")
        return {"status": "ERROR", "exit_code": rc}
    logger.log("Odds API: captura completada.")
    return {"status": "OK", "estimated_cost": plan["estimated_cost"]}


def _eligible_batch(
    batches: list[dict[str, Any]],
    min_lead: int,
    attempted_hours: set[tuple[str, str]],
    simulated_covered_until: datetime | None,
) -> tuple[dict[str, Any] | None, list[str]]:
    skips: list[str] = []
    for b in batches:
        key = (str(b.get("date")), str(b.get("hour")))
        label = f"{key[0]} {key[1]}"
        if b.get("hidden"):
            continue
        if b.get("state") != "SIN_PREPARAR":
            continue
        if key in attempted_hours:
            continue
        if simulated_covered_until is not None:
            start = datetime.fromisoformat(b["from_madrid"])
            if start < simulated_covered_until:
                skips.append(f"{label}: CUBIERTO_POR_LOTE (simulado)")
                continue
        if b.get("past"):
            skips.append(f"{label}: HORA_PASADA")
            continue
        verified = int(b.get("verified") or 0)
        if verified <= 0:
            skips.append(f"{label}: 0 verificados")
            continue
        lead = b.get("lead_minutes_first")
        if lead is not None and float(lead) < min_lead:
            skips.append(f"{label}: margen insuficiente ({lead}m < {min_lead}m)")
            continue
        return b, skips
    return None, skips


def _estimate_batch_calls(n_verified: int, skip_settle_scores: bool) -> tuple[int, int, int]:
    deep = DEEP_API_CALLS_PER_FIXTURE * n_verified
    half = HALF_STATS_CALLS_PER_FIXTURE * n_verified + HALF_STATS_SETTLE_CALLS
    players = PLAYER_HISTORY_CALLS_PER_FIXTURE * n_verified
    settle_buf = 0 if skip_settle_scores else 10
    return deep, half, deep + half + players + settle_buf


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--date", default=None, help="Fecha Madrid YYYY-MM-DD (por defecto hoy)")
    parser.add_argument("--eval-dir", type=Path, default=None, help="Forzar una carpeta de corrida concreta")
    parser.add_argument("--dry-run", action="store_true", help="Simula todo sin gastar red ni escribir en el ledger")
    parser.add_argument("--max-api-calls", type=int, default=7000, help="Tope de llamadas API-Football en la noche (7000)")
    parser.add_argument("--odds-max-credits", type=int, default=30, help="Tope de créditos The Odds API (30)")
    parser.add_argument("--skip-odds-api", action="store_true", help="Omitir captura previa de Pinnacle / The Odds API")
    parser.add_argument("--skip-settle-scores", action="store_true", help="Pasar --skip-settle-scores a hour-batch-prepare")
    parser.add_argument("--min-lead", type=int, default=45, help="Margen mínimo antes del primer partido del lote en min (45)")
    parser.add_argument("--pause-minutes", type=int, default=60,
                        help=f"TOPE de la pausa entre lotes en min (60). La pausa real es de {PAUSE_BETWEEN_BATCHES} min; "
                             "0 = sin pausa.")
    parser.add_argument("--no-auto-retry", action="store_true",
                        help="No reintentar al final los partidos con ERROR_REINTENTABLE")
    parser.add_argument("--max-batches", type=int, default=20, help="Tope de seguridad de lotes por ejecución (20)")
    parser.add_argument("--sleep-after", action="store_true", help="Poner la Mac en reposo (pmset sleepnow) al terminar sin errores")
    args = parser.parse_args(argv)

    now = datetime.now(TZ)
    day_str = args.date or now.date().isoformat()
    mode_tag = "dryrun" if args.dry_run else "run"
    log_path = LOG_ROOT / f"nightly_{day_str}_{now.strftime('%H%M%S')}_{mode_tag}.log"
    logger = Logger(log_path)
    caffeinate_proc = None
    lock_fh = None

    try:
        LOG_ROOT.mkdir(parents=True, exist_ok=True)
        lock_fh = LOCK_FILE.open("w", encoding="utf-8")
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logger.log("Otra instancia de nightly_batches está corriendo. Saliendo sin hacer nada.")
            return 0
        lock_fh.write(f"pid={os.getpid()} started={now.isoformat()} mode={mode_tag}\n")
        lock_fh.flush()

        logger.log("=" * 68)
        logger.log(
            f"INICIO nightly_batches ({mode_tag.upper()}) | fecha={day_str} | "
            f"max_api_calls={args.max_api_calls} | odds_max_credits={args.odds_max_credits} | "
            f"min_lead={args.min_lead}m | pause={args.pause_minutes}m"
        )
        logger.log(f"Log: {log_path}")

        if not args.dry_run:
            caffeinate_proc = _start_caffeinate(logger)

        if args.eval_dir:
            run_dir = args.eval_dir.expanduser().resolve()
            if not run_dir.is_dir():
                logger.log(f"ERROR: --eval-dir no existe: {run_dir}")
                _finish("ERROR", "La carpeta de la corrida no existe.", day=day_str, dry_run=args.dry_run)
                return 1
        else:
            run_dir, err = _find_first_run(day_str)
            if run_dir is None:
                logger.log(f"No hay corrida para {day_str} ({err or 'no encontrada'}). Nada que hacer.")
                _finish("SIN_CORRIDA", f"No hay Fase 1 para el {day_str}: no se preparó ningún lote.", day=day_str,
                        dry_run=args.dry_run)
                return 0

        curation = _check_curation(run_dir, logger)
        if not curation["ranking_exists"]:
            logger.log("ABORTANDO: la corrida aún no tiene ranking_fase1.md.")
            _finish("FASE1_SIN_TERMINAR", f"La Fase 1 del {day_str} no terminó (falta el ranking): no se preparó ningún "
                    f"lote. {curation['bwin_pending']} partido(s) sin enlace con la casa.", day=day_str,
                    run_dir=run_dir, dry_run=args.dry_run)
            return 0
        if curation["verified_count"] <= 0:
            logger.log("ABORTANDO: 0 partidos verificados en la corrida.")
            _finish("SIN_PARTIDOS_ENLAZADOS", "Ningún partido está enlazado con la casa: no se preparó ningún lote.",
                    day=day_str, run_dir=run_dir, dry_run=args.dry_run)
            return 0

        batches, hidden, err = _fetch_batches(run_dir)
        if err:
            logger.log(f"ERROR al consultar batch-list: {err}")
            _finish("ERROR", "No se pudo leer la lista de lotes.", day=day_str, run_dir=run_dir, dry_run=args.dry_run)
            return 1

        open_verified_fids: list[int] = []
        verified_set = set(curation["verified_fixture_ids"])
        for b in batches:
            if not b.get("hidden") and not b.get("past") and b.get("state") == "SIN_PREPARAR":
                lead = b.get("lead_minutes_first")
                if lead is None or float(lead) >= args.min_lead:
                    for fid in b.get("fixture_ids") or []:
                        if int(fid) in verified_set:
                            open_verified_fids.append(int(fid))
        open_verified_fids = sorted(set(open_verified_fids))

        if not open_verified_fids:
            logger.log("No hay lotes abiertos con partidos verificados y margen suficiente. Nada que hacer.")
            _finish("SIN_LOTES_ABIERTOS", "No quedaban lotes por preparar.", day=day_str, run_dir=run_dir,
                    dry_run=args.dry_run)
            return 0

        # Paso 1: captura previa de Pinnacle / The Odds API
        odds_result: dict[str, Any]
        if args.skip_odds_api:
            logger.log("Odds API omitida por --skip-odds-api.")
            odds_result = {"status": "SKIPPED", "reason": "flag"}
        else:
            odds_result = _run_odds_capture(run_dir, open_verified_fids, args.odds_max_credits, args.dry_run, logger)

        # Paso 2: bucle anti-solapamiento de lotes
        attempted: set[tuple[str, str]] = set()
        prepared_summary: list[dict[str, Any]] = []
        skipped_notes: list[str] = []
        capture_failures: list[dict[str, Any]] = []
        simulated_covered_until: datetime | None = None
        api_calls_used = 0
        had_error = False

        for idx in range(1, args.max_batches + 1):
            batches, _, err = _fetch_batches(run_dir)
            if err:
                logger.log(f"ERROR al refrescar batch-list: {err}")
                had_error = True
                break

            target, skips = _eligible_batch(batches, args.min_lead, attempted, simulated_covered_until)
            for s in skips:
                if s not in skipped_notes:
                    skipped_notes.append(s)

            if target is None:
                logger.log("No quedan lotes pendientes elegibles.")
                break

            key = (str(target["date"]), str(target["hour"]))
            label = f"{key[0]} {key[1]} ({target['from_madrid'][11:16]}–{target['to_madrid'][11:16]})"
            n_ver = int(target.get("verified") or 0)
            deep_def, half_def, est_total = _estimate_batch_calls(n_ver, args.skip_settle_scores)
            remaining_api = args.max_api_calls - api_calls_used

            if remaining_api <= 0:
                logger.log(f"TOPE API-Football alcanzado ({api_calls_used}/{args.max_api_calls}). Deteniendo.")
                skipped_notes.append(f"{label}: TOPE_API_FOOTBALL ({args.max_api_calls})")
                break

            # Cap por presupuesto restante (dejando margen para player_history + settle).
            reserve_players = PLAYER_HISTORY_CALLS_PER_FIXTURE * n_ver + (0 if args.skip_settle_scores else 10)
            usable = max(0, remaining_api - reserve_players)
            deep_cap = min(deep_def, usable)
            half_cap = min(half_def, max(0, usable - deep_cap))

            attempted.add(key)

            if args.dry_run:
                logger.log(
                    f"[DRY-RUN] Lote #{idx}: {label} | ver={n_ver} | lead={target.get('lead_minutes_first')}m | "
                    f"tope deep={deep_cap}, half={half_cap} (~{est_total} máx.) | "
                    f"cmd: hour-batch-prepare --eval-dir {run_dir.name} --hour {target['hour']} "
                    f"--date {target['date']} --confirm-external --deep-api-calls {deep_cap} --half-stats-calls {half_cap}"
                    + (" --skip-settle-scores" if args.skip_settle_scores else "")
                )
                prepared_summary.append({"batch": label, "verified": n_ver, "status": "DRY_RUN", "est_max_calls": est_total})
                simulated_covered_until = datetime.fromisoformat(target["to_madrid"])
                api_calls_used += est_total
                # En dry-run verificamos si quedaría otro lote para solo mostrar el aviso de pausa.
                next_target, _ = _eligible_batch(batches, args.min_lead, attempted, simulated_covered_until)
                if next_target is not None and args.pause_minutes > 0:
                    logger.log(f"[DRY-RUN] Pausaría {_pause_minutes(args.pause_minutes)} min antes de {next_target['date']} {next_target['hour']}.")
                continue

            cmd = [
                str(PYTHON),
                str(PREMATCH_STEPS),
                "hour-batch-prepare",
                "--eval-dir",
                str(run_dir),
                "--hour",
                str(target["hour"]),
                "--date",
                str(target["date"]),
                "--confirm-external",
                "--deep-api-calls",
                str(deep_cap),
                "--half-stats-calls",
                str(half_cap),
            ]
            if args.skip_settle_scores:
                cmd.append("--skip-settle-scores")

            t0 = time.monotonic()
            logger.log(
                f"--- Lote #{idx}: {label} | ver={n_ver} | lead={target.get('lead_minutes_first')}m | "
                f"presupuesto API restante={remaining_api}/{args.max_api_calls} ---"
            )
            logger.log("Ejecutando: " + " ".join(cmd))
            proc = subprocess.Popen(
                cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                logger.write_raw("  " + line)
            rc = proc.wait()
            elapsed_min = round((time.monotonic() - t0) / 60, 1)

            packet_dir = _latest_packet_dir(target.get("folder"))
            batch_http_calls = _count_api_calls_in_packet(packet_dir)
            batch_calls_counted = batch_http_calls + (PLAYER_HISTORY_CALLS_PER_FIXTURE * n_ver)
            api_calls_used += batch_calls_counted

            if rc == 0:
                status = "OK"
            else:
                status = f"ERROR({rc})"
                had_error = True

            logger.log(
                f"Lote #{idx} finalizado: {status} | {elapsed_min} min | "
                f"API HTTP contadas={batch_http_calls} (+{PLAYER_HISTORY_CALLS_PER_FIXTURE * n_ver} est. jugadores) | "
                f"acumulado noche={api_calls_used}/{args.max_api_calls}"
            )
            prepared_summary.append({
                "batch": label,
                "verified": n_ver,
                "status": status,
                "elapsed_min": elapsed_min,
                "api_calls": batch_calls_counted,
            })
            for issue in _packet_fixture_issues(packet_dir):
                capture_failures.append({**issue, "hour": target["hour"], "date": target["date"], "packet_dir": packet_dir})
            if capture_failures:
                logger.log(f"AVISO: {sum(1 for x in capture_failures if x['hour'] == target['hour'] and x['date'] == target['date'])} "
                           f"partido(s) de este lote sin cuotas; se reintentan al final de la noche.")

            # Comprobar si queda un siguiente lote antes de dormir
            if args.pause_minutes > 0:
                next_batches, _, nerr = _fetch_batches(run_dir)
                if not nerr:
                    nxt, _ = _eligible_batch(next_batches, args.min_lead, attempted, None)
                    if nxt is not None:
                        pause_min = _pause_minutes(args.pause_minutes)
                        sleep_secs = pause_min * 60
                        lead_next = nxt.get("lead_minutes_first")
                        if lead_next is not None:
                            max_safe = int((float(lead_next) - args.min_lead - 5) * 60)
                            if max_safe < sleep_secs:
                                sleep_secs = max(0, max_safe)
                                logger.log(
                                    f"AVISO: recortando pausa a {sleep_secs // 60} min para no perder el margen "
                                    f"del lote {nxt['date']} {nxt['hour']}."
                                )
                        if sleep_secs > 0:
                            wake_at = (datetime.now(TZ) + timedelta(seconds=sleep_secs)).strftime("%H:%M")
                            logger.log(
                                f"Pausa de {sleep_secs // 60} min antes del siguiente lote "
                                f"({nxt['date']} {nxt['hour']}); reanuda a las {wake_at}. "
                                f"(lote anterior terminado: {n_ver} partidos)"
                            )
                            time.sleep(sleep_secs)

        # Reintento automático (una vez) de los partidos que quedaron sin cuotas por un error transitorio.
        retry_outcome: dict[int, str] = {}
        if capture_failures and not args.dry_run and not args.no_auto_retry:
            logger.log(f"Reintentando {sum(1 for x in capture_failures if x['status'] in RETRYABLE_STATUSES)} partido(s) sin cuotas...")
            retry_outcome = _retry_failed_fixtures(run_dir, capture_failures, logger, args.skip_settle_scores)
        unlinked = _unlinked_upcoming(run_dir)

        # Resumen final
        logger.log("=" * 68)
        logger.log(f"RESUMEN FINAL ({mode_tag.upper()}) · {day_str}")
        logger.log(f"  Odds API (Pinnacle): {odds_result.get('status')}")
        logger.log(f"  Lotes procesados: {len(prepared_summary)}")
        for item in prepared_summary:
            extra = f" | {item.get('elapsed_min')}m | API~{item.get('api_calls')}" if "elapsed_min" in item else f" | máx~{item.get('est_max_calls')}"
            logger.log(f"    - {item['batch']} | {item['verified']} part. | {item['status']}{extra}")
        if skipped_notes:
            logger.log("  Saltados:")
            for s in skipped_notes:
                logger.log(f"    - {s}")
        if capture_failures or unlinked:
            logger.log("  PARTIDOS SIN CUOTAS O SIN ENLACE (revisar en la consola, pantalla de lotes):")
            outcome_text = {
                "RECUPERADO": "recuperado en el reintento automático",
                "SIGUE_SIN_CUOTAS": "SIGUE SIN CUOTAS: reintentar a mano en la consola",
                "YA_EMPEZO": "ya empezó, no se puede recuperar",
            }
            for x in capture_failures:
                fid = int(x["fixture_id"])
                if x["status"] == "NO_DISPONIBLE_BWIN":
                    what = "la casa retiró el evento"
                else:
                    what = outcome_text.get(retry_outcome.get(fid, ""), "sin reintento (--no-auto-retry o simulación)")
                logger.log(f"    - {x['home']} – {x['away']} ({fid}, {str(x['kickoff_madrid'])[11:16]}): {x['status']} | {what}")
            for r in unlinked:
                logger.log(
                    f"    - {r.get('home')} – {r.get('away')} ({r.get('fixture_id')}, {str(r.get('kickoff_madrid'))[11:16]}, "
                    f"{r.get('league')}): SIN ENLACE | {r.get('reason') or r.get('bwin_state')}"
                )
        logger.log(f"  API-Football acumulada (est.): {api_calls_used}/{args.max_api_calls}")
        logger.log(f"  Log completo: {log_path}")
        logger.log("=" * 68)

        still_missing = sum(1 for x in capture_failures if x["status"] in RETRYABLE_STATUSES
                            and retry_outcome.get(int(x["fixture_id"])) != "RECUPERADO")
        incomplete = had_error or still_missing > 0
        _finish("INCOMPLETO" if incomplete else "OK",
                f"{sum(1 for x in prepared_summary if x['status'] == 'OK')} de {len(prepared_summary)} lotes preparados"
                + (f"; {still_missing} partido(s) sin cuotas" if still_missing else "")
                + (f"; {len(unlinked)} sin enlace con la casa" if unlinked else "") + ".",
                day=day_str, run_dir=run_dir, dry_run=args.dry_run,
                extra={"lotes": [{k: x.get(k) for k in ("batch", "verified", "status")} for x in prepared_summary],
                       "saltados": skipped_notes, "sin_cuotas": still_missing, "sin_enlace": len(unlinked)})
        if not args.dry_run:
            ok_count = sum(1 for x in prepared_summary if x["status"] == "OK")
            _notify_macos(
                "bet-tactical-engine · Lotes nocturnos",
                f"{ok_count}/{len(prepared_summary)} lotes OK · Odds API: {odds_result.get('status')} · API~{api_calls_used}",
            )
            if args.sleep_after and not had_error:
                logger.log("Activando reposo de macOS (pmset sleepnow)...")
                subprocess.run(["/usr/bin/pmset", "sleepnow"], check=False)

        return 1 if had_error else 0
    except Exception as exc:
        logger.log(f"ERROR inesperado: {type(exc).__name__}: {exc}")
        _finish("ERROR", f"El proceso nocturno se detuvo por un error: {type(exc).__name__}.", day=day_str,
                dry_run=args.dry_run)
        raise
    finally:
        if caffeinate_proc is not None and caffeinate_proc.poll() is None:
            caffeinate_proc.terminate()
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                lock_fh.close()
            except OSError:
                pass
        logger.close()


if __name__ == "__main__":
    raise SystemExit(main())
