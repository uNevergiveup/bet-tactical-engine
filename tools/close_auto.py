#!/usr/bin/env python3
"""Cierre automático de cuotas (decisión del usuario, 2026-12-23): lo lanza launchd cada 5 minutos.

Mira en el ledger (solo lectura, sin cargar el motor) si algún partido con respaldo pendiente o apuesta
registrada empieza en 12 minutos o menos y aún no tiene captura de cierre en esa ventana. Si no lo hay, termina sin
tocar internet. Si lo hay, lanza `prematch_steps.py hour-batch-close-capture` de esos partidos: abre la casa de
la corrida y deja el CLV del pick y de la apuesta. Un fallo se reintenta solo en la siguiente pasada, hasta 2 min
antes del inicio. Con el Mac dormido no corre; al despertar, launchd lo lanza una vez.

Uso manual:  tools/close_auto.py --dry-run   (qué capturaría ahora, sin abrir la casa)
Estado para la consola: outputs/logs/close_auto/estado.json
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_LEAD, MIN_LEAD = 12, 2
STATE = Path("outputs/logs/close_auto/estado.json")


def _utc(stamp) -> datetime | None:
    try:
        value = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _connect(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _captured(conn, fixture_id: int, since: datetime) -> bool:
    rows = conn.execute("SELECT captured_at_utc FROM bwin_snapshots WHERE fixture_id = ? AND stage = 'CIERRE_MERCADO'",
                        (fixture_id,))
    return any((at := _utc(r[0])) and at >= since for r in rows)


def due(db: Path, now: datetime, max_lead: int = MAX_LEAD) -> list[dict]:
    """Partidos que toca capturar ahora: `{fixture_id, kickoff, run, slot}` (corrida y lote del último cierre)."""
    if not db.is_file():
        return []
    with closing(_connect(db)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"llm_pivots", "bwin_snapshots"} <= tables:
            return []
        bets = {r[0] for r in conn.execute("SELECT fixture_id FROM placed_bets WHERE status = 'ABIERTA'")} \
            if "placed_bets" in tables else set()
        latest: dict[int, dict] = {}
        for r in conn.execute("SELECT fixture_id, kind, kickoff_utc, response_path FROM llm_pivots "
                              "WHERE settlement_status IS NULL ORDER BY id"):
            kickoff, parts = _utc(r["kickoff_utc"]), Path(r["response_path"] or "").parts
            if not kickoff or "hour_batches" not in parts[:-1]:
                continue
            if not MIN_LEAD <= (kickoff - now).total_seconds() / 60 <= max_lead:
                continue
            if r["kind"] != "RESPALDO" and r["fixture_id"] not in bets:
                continue
            at = parts.index("hour_batches")
            latest[r["fixture_id"]] = {"fixture_id": r["fixture_id"], "kickoff": kickoff,
                                       "run": str(Path(*parts[:at])), "slot": parts[at + 1]}
        return [x for x in latest.values()
                if not _captured(conn, x["fixture_id"], x["kickoff"] - timedelta(minutes=max_lead))]


def missed(db: Path, now: datetime, hours: int = 24) -> list[int]:
    """Partidos con respaldo o apuesta que ya empezaron (últimas `hours` h) sin captura de cierre en su ventana:
    casi siempre, el Mac estaba dormido. Esa cuota ya no se puede recuperar; sirve para que se vea."""
    if not db.is_file():
        return []
    with closing(_connect(db)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"llm_pivots", "bwin_snapshots"} <= tables:
            return []
        kickoffs: dict[int, datetime] = {}
        for r in conn.execute("SELECT fixture_id, kickoff_utc, registered_at_utc FROM llm_pivots WHERE kind = 'RESPALDO' "
                              "AND COALESCE(settlement_status, '') != 'WITHDRAWN'"):
            kickoff, registered = _utc(r["kickoff_utc"]), _utc(r["registered_at_utc"])
            if kickoff and registered and registered < kickoff <= now and now - kickoff <= timedelta(hours=hours):
                kickoffs[r["fixture_id"]] = kickoff
        return sorted(f for f, k in kickoffs.items() if not _captured(conn, f, k - timedelta(minutes=MAX_LEAD)))


def _notify(message: str) -> None:
    try:
        subprocess.run(["osascript", "-e", f'display notification "{message}" with title "Cuota de cierre"'],
                       check=False, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def commands(items: list[dict]) -> list[tuple[list[str], list[int]]]:
    """Un comando por lote. `slot` es el nombre de la carpeta del lote: «2026-12-23_1900»."""
    groups: dict[tuple[str, str], list[int]] = {}
    for x in items:
        groups.setdefault((x["run"], x["slot"]), []).append(x["fixture_id"])
    out = []
    for (run, slot), ids in groups.items():
        date, hour = slot.split("_")
        out.append((["hour-batch-close-capture", "--eval-dir", run, "--hour", f"{hour[:2]}:00", "--date", date,
                     *[a for i in ids for a in ("--fixture-id", str(i))], "--confirm-external"], ids))
    return out


def _write_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def tick(root: Path, db: Path, now: datetime, *, run=subprocess.run, notify=_notify) -> dict:
    path = root / STATE
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    items = due(db, now)
    state["ultima_ejecucion_utc"] = now.replace(microsecond=0).isoformat()
    if items:
        reasons: dict[int, str] = {}
        for args, ids in commands(items):
            print(f"[{now:%Y-%m-%dT%H:%M:%SZ}] captura de cierre: {ids}", flush=True)
            try:
                res = run([str(root / ".venv/bin/python"), str(root / "prematch_steps.py"), *args], cwd=root,
                          capture_output=True, text=True, timeout=240)
                print(res.stdout, res.stderr, flush=True)
                lines = (res.stdout + "\n" + res.stderr).strip().splitlines()
                for i in ids:
                    reasons[i] = next((x.strip() for x in lines if str(i) in x and ("fallida" in x or "omitido" in x)),
                                      lines[-1].strip() if lines and res.returncode else "sin captura guardada")
            except (OSError, subprocess.SubprocessError) as exc:
                reasons.update({i: f"{type(exc).__name__}: {exc}"[:300] for i in ids})
        # La prueba de que se capturó es la fila del ledger, no el código de salida.
        with closing(_connect(db)) as conn:
            ok = [x["fixture_id"] for x in items
                  if _captured(conn, x["fixture_id"], x["kickoff"] - timedelta(minutes=MAX_LEAD))]
        state.update(ultima_captura_utc=state["ultima_ejecucion_utc"], capturados=ok,
                     fallidos=[{"fixture_id": x["fixture_id"], "motivo": reasons.get(x["fixture_id"], "")[:300]}
                               for x in items if x["fixture_id"] not in ok])
    lost = missed(db, now)
    new = [f for f in lost if f not in (state.get("sin_captura_24h") or [])]
    if new:
        notify(f"{len(new)} partido(s) empezaron sin cuota de cierre. ¿El Mac estaba dormido?")
    state["sin_captura_24h"] = lost
    _write_state(path, state)
    return state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Captura de cierre automática (launchd, cada 5 min)")
    parser.add_argument("--dry-run", action="store_true", help="Solo lista qué capturaría ahora")
    args = parser.parse_args(argv)
    db, now = ROOT / "outputs/ledger/ledger.sqlite", datetime.now(timezone.utc)
    if args.dry_run:
        print(json.dumps([cmd for cmd, _ in commands(due(db, now))], ensure_ascii=False, indent=2))
        return 0
    tick(ROOT, db, now)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
