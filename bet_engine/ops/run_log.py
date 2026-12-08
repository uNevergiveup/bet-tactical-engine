"""Registro amigable de ejecuciones de `prematch_steps.py` (solo stdlib).

- Consola (modo `friendly`, por defecto en una terminal): solo pasos, estado por partido, avisos y un
  resumen final con el estado de la ejecución y qué hacer para resolver lo pendiente.
- Archivo: TODO el detalle técnico en `outputs/logs/<AAAA-MM-DD>/<HHMMSS>_<comando>.log`.
- Ledger: una fila por ejecución en `command_runs` (trazabilidad: comando, estados, avisos, log).

Modo `raw` (todo a consola, como antes): `--verbose`, `BET_LOG_MODE=raw`, o salida no interactiva
(tuberías/subprocesos que parsean la salida, p. ej. `horizon_scan.py`). Nada aquí aborta un comando.
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
import time
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

# estado -> (tipo, qué significa, qué hacer). tipo: OK | PENDIENTE | ERROR
STATUS_HELP: dict[str, tuple[str, str, str]] = {
    "REVISABLE": ("OK", "Partido listo: cuotas, identidad e historial verificados.",
                  "Lee revision_prefinalistas.md e inventario_familias.md del paquete."),
    "LISTO_REVISION_FINAL": ("OK", "Cierre listo para la revisión final del LLM.",
                             "Escribe resultado_cierre_llm.md y valida con check-cierre-decision."),
    "PRECIO_PENDIENTE": ("PENDIENTE", "La captura de cuotas Bwin no está fresca o falta.",
                         "Recaptura: prematch_steps.py odds-capture --eval-dir <RUN> --fixture-id <ID> --confirm-external"),
    "CAPTURA_PENDIENTE": ("PENDIENTE", "No hay captura de Bwin utilizable para el partido.",
                          "Lanza odds-capture para ese fixture y repite el prepare de la hora."),
    "CUOTAS_EN_CONFLICTO": ("PENDIENTE", "Dos capturas de Bwin no cuadran entre sí.",
                            "Recaptura con odds-capture; si persiste, revisa el diagnóstico en prospective_trial/captures."),
    "HISTORICO_PENDIENTE": ("PENDIENTE", "Falta historial estadístico de algún equipo o jugador.",
                            "Relanza stats-fetch (usa API-Football) o deja el partido fuera."),
    "CONTRATO_PENDIENTE": ("PENDIENTE", "El mercado no tiene regla de liquidación verificada.",
                           "Solo observación; no apostar ese mercado."),
    "LIQUIDACION_PENDIENTE": ("PENDIENTE", "Props con liquidación sin reconciliar (Opta vs API-Football).",
                              "Solo con validación táctica del LLM; props siguen en modo exploratorio."),
    "XI_PENDIENTE": ("PENDIENTE", "Falta el XI oficial y los candidatos dependen de él.",
                     "Repite el refresh cuando salgan las alineaciones (≈ T-60), o usa --lineup-mode sin-xi."),
    "BLOQUEO_OPERATIVO": ("PENDIENTE", "Bloqueo de reglas (horario, identidad o precio) para este partido.",
                          "Mira el motivo en estado.json del partido; normalmente se resuelve recapturando."),
    "CIERRE_OPERATIVO": ("PENDIENTE", "Ya es demasiado tarde para este partido (cerca del inicio o empezado).",
                         "Nada que hacer: queda registrado en el ledger."),
    "DATOS_INSUFICIENTES": ("PENDIENTE", "La ficha profunda del partido no tiene datos suficientes (eventos, alineaciones o estadísticas).",
                            "Descartado del lote: no admite prefinalistas. Mira ficha_partido.md del evento para ver qué falta."),
    "NO_DISPONIBLE_BWIN": ("PENDIENTE", "Bwin retiró el evento («este evento no está disponible»): aplazado, "
                                        "cancelado o sin oferta.",
                           "Descartado del lote; no hace falta repetir. Si crees que vuelve a estar en Bwin, "
                           "repite el prepare de esa hora."),
    "ERROR_REINTENTABLE": ("ERROR", "Falló algo transitorio (red, página, API).",
                           "Repite el mismo comando; si vuelve a fallar, abre el log completo."),
}
OK_KIND, PENDING_KIND, ERROR_KIND = "OK", "PENDIENTE", "ERROR"

# fragmento de error -> qué hacer
ERROR_HELP: dict[str, str] = {
    "BWIN_EVENT_UNAVAILABLE": "Bwin retiró ese evento (aplazado, cancelado o sin oferta): queda descartado, no hace falta repetir.",
    "NO_VERIFIED_FIXTURES_IN_HOUR": "No hay partidos verificados en esa hora: normal en la rejilla de 2 h. Prueba otra --hour.",
    "LIVE_ODDS_CAPTURE_REQUIRES_REAL_CLOCK": "Quita --asof: una captura en vivo usa la hora real.",
    "NO_SHORTLIST_CANDIDATES_FOR_REQUESTED_FIXTURE": "Ese fixture no está en el shortlist: revisa --fixture-id o el --shortlist.",
    "NO_SHORTLIST_FIXTURES_SELECTED_FOR_RESEARCH": "El shortlist está vacío: no hay nada que investigar en esa hora.",
    "HOUR_SHORTLIST_FIXTURE_IDENTITY_OR_KICKOFF_CHANGED": "El partido cambió de hora o identidad: repite hour-batch-prepare.",
    "HOUR_INITIAL_SNAPSHOT_HASH_MISMATCH": "La captura inicial cambió: repite hour-batch-prepare de esa hora.",
    "FIXTURE_OR_BWIN_IDENTITY_NOT_VERIFIED_IN_RUN": "El partido no tiene identidad Bwin verificada: bwin-scan / bwin-bind.",
    "FIXTURE_API_MISSING_FULLTIME_SCORE": "El partido aún no tiene marcador final en API-Football: liquida más tarde.",
    "MANUAL_LINEUPS_REQUIRE_XI_CONFIRMED_AND_ONE_FIXTURE_ID": "Con --manual-lineups-json usa --lineup-mode xi-confirmado y un solo --fixture-id.",
    "INVALID_HOUR_SHORTLIST_SCHEMA": "El JSON de prefinalistas está mal formado: revísalo o usa prefinalistas_quant_auto.json.",
    "MISSING_REQUIRED_ARTIFACT": "Falta un archivo de una fase anterior: revisa --eval-dir o lanza antes el paso que indica el error.",
    "No such file or directory": "Falta un archivo o carpeta: revisa la ruta de --eval-dir / --shortlist.",
    "confirm-external": "Este comando usa red: añade --confirm-external si de verdad quieres lanzarlo.",
}
GENERIC_ERROR_HELP = "Abre el log completo (ruta abajo) y busca la primera línea con ERROR o Traceback."

KEY_ARTIFACTS = ("lote_json", "prefinalistas_quant_auto_json", "prefinalistas_provisionales_json", "cierre_json",
                 "boleta_ejecucion_md", "liquidacion_json")
MAX_CONSOLE_WARNINGS = 8

_STATUS_RE = re.compile(r"^\[(hour-batch-[a-z]+)\]\s+(\d+)\s+([A-Z][A-Z_]+)(?:\s*\|\s*(.*))?")
_STEP_RE = re.compile(r"^\$\s+\S*python\S*\s+(?:-B\s+)?(\S+)")
_ARTIFACT_RE = re.compile(r"^\s+([a-z_]+(?:_json|_md))(?:\s*\[\d+\])?:\s+(\S+)")
_WARN_RE = re.compile(r"\[WARN\]|\bAviso\b|\bWARNING\b", re.IGNORECASE)
_ERROR_RE = re.compile(r"^(ERROR\b|Traceback|\w+Error:)")


# Comandos largos de pipeline: consola resumida. Los de consulta (phase1-list, status, bwin-list,
# check-cierre-decision...) imprimen lo que el usuario quiere leer: van siempre en raw (pero con log).
FRIENDLY_COMMANDS = frozenset({
    "phase1-run", "hour-batch-prepare", "hour-batch-research", "hour-batch-refresh", "hour-batch-settle",
    "odds-capture", "stats-fetch", "bwin-scan", "bwin-verify", "discover", "filter", "patterns", "model",
    "lineup-refresh", "fixture-update",
})


def resolve_mode(argv: list[str], stream: Any = None) -> tuple[str, list[str]]:
    """(`friendly`|`raw`, argv sin `--verbose`)."""
    clean = [a for a in argv if a != "--verbose"]
    env = os.environ.get("BET_LOG_MODE", "").strip().lower()
    command = next((a for a in clean if not a.startswith("-")), None)
    if (len(clean) != len(argv) or env == "raw" or command not in FRIENDLY_COMMANDS
            or "-h" in clean or "--help" in clean):
        return "raw", clean
    if env == "friendly":
        return "friendly", clean
    stream = stream if stream is not None else sys.__stdout__
    return ("friendly" if getattr(stream, "isatty", lambda: False)() else "raw"), clean


def error_hint(text: str) -> str:
    for fragment, hint in ERROR_HELP.items():
        if fragment in text:
            return hint
    return GENERIC_ERROR_HELP


class RunSummary:
    """Acumula lo que pasa por la salida y lo convierte en estado + qué hacer."""

    def __init__(self, command: str) -> None:
        self.command = command
        self.fixtures: dict[str, dict[str, Any]] = {}
        self.warnings: list[str] = []
        self.errors: list[str] = []
        self.artifacts: dict[str, str] = {}
        self.steps: list[str] = []

    def feed(self, line: str) -> str | None:
        """Registra la línea y devuelve lo que se muestra en consola (None = solo al log)."""
        text = line.rstrip("\n")
        if not text.strip():
            return None
        if m := _STATUS_RE.match(text):
            _, fid, status, reason = m.groups()
            self.fixtures[fid] = {"status": status, "reason": reason}
            kind = STATUS_HELP.get(status, (PENDING_KIND, "", ""))[0]
            icon = {"OK": "✓", "PENDIENTE": "…", "ERROR": "✗"}[kind]
            return f"  {icon} partido {fid}: {status}" + (f" ({reason})" if reason else "")
        if m := _STEP_RE.match(text):
            script = Path(m.group(1)).name
            self.steps.append(script)
            return f"▸ {script}"
        if m := _ARTIFACT_RE.match(text):
            self.artifacts.setdefault(m.group(1), m.group(2))
            return None
        if _ERROR_RE.match(text.strip()):
            self.errors.append(text.strip())
            return f"  ✗ {text.strip()}"
        if _WARN_RE.search(text):
            clean = re.sub(r"^\s*(\[WARN\]|\[[a-z-]+\]\s*Aviso:?)\s*", "", text.strip())
            if clean in self.warnings:
                return None
            self.warnings.append(clean)
            if len(self.warnings) <= MAX_CONSOLE_WARNINGS:
                return f"  ⚠ {clean}"
            return None
        return None

    def overall(self, exit_code: int) -> str:
        if exit_code != 0 or (self.errors and not self.fixtures):
            return "FALLÓ"
        kinds = {STATUS_HELP.get(f["status"], (PENDING_KIND,))[0] for f in self.fixtures.values()}
        # Un ERROR de un solo partido (p. ej. el scraper de Bwin) con el comando terminado no tumba el lote.
        if ERROR_KIND in kinds or self.errors:
            return "CON_ERRORES_PARCIALES"
        if PENDING_KIND in kinds:
            return "CON_PENDIENTES"
        return "OK_CON_AVISOS" if self.warnings else "OK"

    def as_dict(self, exit_code: int) -> dict[str, Any]:
        return {"command": self.command, "overall": self.overall(exit_code), "exit_code": exit_code,
                "status_counts": dict(Counter(f["status"] for f in self.fixtures.values())),
                "fixtures": self.fixtures, "warnings": self.warnings, "errors": self.errors,
                "artifacts": self.artifacts, "steps": self.steps}


_OVERALL_TEXT = {
    "OK": "✅ OK", "OK_CON_AVISOS": "✅ OK con avisos", "CON_PENDIENTES": "🟡 Terminó con partidos pendientes",
    "CON_ERRORES_PARCIALES": "🟠 Terminó, pero algún partido falló", "FALLÓ": "❌ FALLÓ",
}


def render_summary(summary: dict[str, Any], *, label: str, seconds: float, log_path: Path | None) -> str:
    mins, secs = divmod(int(round(seconds)), 60)
    lines = ["", f"━━ {label} ━━ {_OVERALL_TEXT[summary['overall']]} · {mins}m {secs:02d}s"]
    counts = summary["status_counts"]
    if counts:
        lines.append(f"Partidos: {sum(counts.values())} → " + " · ".join(f"{k} {v}" for k, v in sorted(counts.items())))
        for status in sorted(counts):
            kind, meaning, fix = STATUS_HELP.get(status, (PENDING_KIND, "Estado sin descripción.", "Mira el log."))
            ids = [fid for fid, f in summary["fixtures"].items() if f["status"] == status]
            lines.append(f"  • {status} ({len(ids)}): {meaning}")
            if kind != OK_KIND:
                lines.append(f"    → Qué hacer: {fix}")
                lines.append(f"    → Partidos: {', '.join(ids[:10])}" + (" …" if len(ids) > 10 else ""))
    if summary["errors"]:
        lines.append(f"Error: {summary['errors'][-1]}")
        lines.append(f"  → Qué hacer: {error_hint(' '.join(summary['errors']))}")
    if summary["warnings"]:
        extra = len(summary["warnings"]) - MAX_CONSOLE_WARNINGS
        lines.append(f"Avisos: {len(summary['warnings'])}" + (f" ({extra} más solo en el log)" if extra > 0 else ""))
    shown = {k: v for k, v in summary["artifacts"].items() if k in KEY_ARTIFACTS}
    if shown:
        lines.append("Archivos clave:")
        lines += [f"  {k}: {v}" for k, v in shown.items()]
    if log_path is not None:
        lines.append(f"Log completo: {log_path}")
    return "\n".join(lines)


class _Tee(io.TextIOBase):
    def __init__(self, console: Any, log_fh: Any, summary: RunSummary, mode: str) -> None:
        self.console, self.log_fh, self.summary, self.mode = console, log_fh, summary, mode
        self._buf = ""

    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        return False

    def write(self, text: str) -> int:
        if self.log_fh is not None:
            self.log_fh.write(text)
        if self.mode == "raw":
            self.console.write(text)
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            shown = self.summary.feed(line)
            if self.mode == "friendly" and shown is not None:
                self.console.write(shown + "\n")
        return len(text)

    def flush(self) -> None:
        if self._buf:
            self.write("\n")
        for stream in (self.log_fh, self.console):
            try:
                if stream is not None and not stream.closed:
                    stream.flush()
            except (ValueError, OSError):
                pass


_RUNS_SCHEMA = """
CREATE TABLE IF NOT EXISTS command_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    command TEXT NOT NULL,
    argv TEXT,
    started_at_utc TEXT NOT NULL,
    finished_at_utc TEXT,
    seconds REAL,
    exit_code INTEGER,
    overall TEXT,
    status_counts TEXT,
    warnings_count INTEGER,
    errors TEXT,
    summary_json TEXT,
    log_path TEXT
);
"""


def record_run(db_path: Path | str, row: dict[str, Any]) -> None:
    import sqlite3

    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.executescript(_RUNS_SCHEMA)
        conn.execute(f"INSERT INTO command_runs ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                     tuple(row.values()))
        conn.commit()


def recent_runs(db_path: Path | str, limit: int = 20) -> list[dict[str, Any]]:
    import sqlite3

    if not Path(db_path).is_file():
        return []
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.row_factory = sqlite3.Row
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='command_runs'").fetchone():
            return []
        return [dict(r) for r in conn.execute(
            "SELECT id, command, started_at_utc, seconds, exit_code, overall, status_counts, warnings_count, log_path "
            "FROM command_runs ORDER BY id DESC LIMIT ?", (int(limit),))]


@contextmanager
def logged_run(command: str, argv: list[str], *, mode: str, log_root: Path, db_path: Path | None) -> Iterator[dict[str, Any]]:
    """Redirige stdout/stderr al log + consola amigable; al salir imprime el resumen y lo guarda.

    Uso: `with logged_run(...) as ctx: ctx["exit_code"] = main(argv)`.
    """
    started = datetime.now(timezone.utc)
    t0 = time.monotonic()
    console = sys.__stdout__ if sys.stdout is sys.__stdout__ else sys.stdout
    log_path: Path | None = None
    log_fh = None
    try:
        folder = log_root / started.strftime("%Y-%m-%d")
        folder.mkdir(parents=True, exist_ok=True)
        log_path = folder / f"{started:%H%M%S}_{command}.log"
        log_fh = log_path.open("w", encoding="utf-8")
        log_fh.write(f"# {command} {' '.join(argv)}\n# inicio {started.isoformat()}\n")
    except OSError:
        log_path, log_fh = None, None
    summary = RunSummary(command)
    tee = _Tee(console, log_fh, summary, mode)
    # En raw, stderr sigue yendo a stderr (los que parsean stdout no ven mezcla); en friendly, a consola.
    tee_err = _Tee(console if mode == "friendly" else sys.__stderr__, log_fh, summary, mode)
    ctx: dict[str, Any] = {"exit_code": 1, "log_path": log_path}
    old_out, old_err = sys.stdout, sys.stderr
    if mode == "friendly":
        console.write(f"▶ {command} · log: {log_path}\n")
    sys.stdout, sys.stderr = tee, tee_err
    try:
        yield ctx
    except BaseException as exc:  # noqa: BLE001 - se registra y se relanza
        tee.write(f"ERROR [{command}]: {type(exc).__name__}: {exc}\n")
        ctx["exit_code"] = ctx.get("exit_code") or 1
        raise
    finally:
        tee.flush()
        tee_err.flush()
        sys.stdout, sys.stderr = old_out, old_err
        seconds = time.monotonic() - t0
        result = summary.as_dict(int(ctx.get("exit_code") or 0))
        if mode == "friendly":
            console.write(render_summary(result, label=command, seconds=seconds, log_path=log_path) + "\n")
            console.flush()
        if log_fh is not None:
            log_fh.write(f"\n# resumen\n{json.dumps(result, ensure_ascii=False, indent=2)}\n")
            log_fh.close()
            tee.log_fh = tee_err.log_fh = None
        if db_path is not None:
            try:
                record_run(db_path, {
                    "command": command, "argv": json.dumps(argv, ensure_ascii=False),
                    "started_at_utc": started.isoformat(), "finished_at_utc": datetime.now(timezone.utc).isoformat(),
                    "seconds": round(seconds, 2), "exit_code": result["exit_code"], "overall": result["overall"],
                    "status_counts": json.dumps(result["status_counts"], ensure_ascii=False),
                    "warnings_count": len(result["warnings"]), "errors": json.dumps(result["errors"], ensure_ascii=False),
                    "summary_json": json.dumps(result, ensure_ascii=False), "log_path": str(log_path) if log_path else None,
                })
            except Exception as exc:  # noqa: BLE001 - la trazabilidad nunca rompe el comando
                (console if mode == "friendly" else sys.stderr).write(f"[run-log] Aviso: no se guardó en el ledger ({exc})\n")
