"""Archivos de las corridas guardados en el ledger (decisión del usuario, 2026-12-18).

`outputs/discovery/` llegó a 4,4 GB: el ledger guardaba filas extraídas y la **ruta** de cada
informe de research, de cada respuesta de cierre y de los marcadores, así que borrar o comprimir
una corrida vieja rompía la lectura. Aquí se guarda el **contenido** (comprimido con zlib) de lo que
el back y la consola siguen leyendo después de cerrar un partido:

- `RESEARCH_REPORT`: el informe de research (`research_reports.file_path`).
- `CIERRE_RESPONSE`: la respuesta de cierre (`llm_decisions.response_path` / `llm_pivots.response_path`).
- `NUMEROS_MOTOR` y `CATALOGO_CIERRE`: `numeros_motor.json` y `catalogo_cierre.json` de la carpeta
  del cierre (los lee `pick_ranking.signals_for_folder`).
- `FINAL_SCORE`: `outputs/ledger/final_scores/<fid>/liquidacion.json`.

La clave es la ruta absoluta, la misma que ya guardan esas columnas. Los lectores usan `read_text` /
`read_json`: primero el disco y, si el archivo ya no está (corrida comprimida con `archive_runs`), la BD.
La caché de API-Football no entra: es la fuente cruda del motor y meterla en SQLite no ahorra espacio.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tarfile
import zlib
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS artifact_files (
    path TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    fixture_id INTEGER,
    sha256 TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    encoding TEXT NOT NULL DEFAULT 'zlib',
    content BLOB NOT NULL,
    stored_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_artifact_files_fixture ON artifact_files(fixture_id, kind);
"""

KINDS = ("RESEARCH_REPORT", "CIERRE_RESPONSE", "NUMEROS_MOTOR", "CATALOGO_CIERRE", "FINAL_SCORE")
# Archivos de la carpeta de un cierre que el back sigue leyendo cuando el partido ya pasó.
CLOSING_SIBLINGS = {"numeros_motor.json": "NUMEROS_MOTOR", "catalogo_cierre.json": "CATALOGO_CIERRE"}
# Nunca se comprimen al archivar una corrida: textos pequeños que se leen a mano y la reconciliación
# de Bwin que usa `league_maintenance`.
ARCHIVE_KEEP_SUFFIXES = (".md",)
ARCHIVE_KEEP_NAMES = ("bwin_scan_reconciliation.json",)
ARCHIVE_NAME = "_archivo_pesado.tar.gz"
ARCHIVE_LIST = "_archivo_pesado.lista.txt"


def key_for(path: Path | str) -> str:
    return os.path.normpath(str(Path(path).expanduser().absolute()))


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)


def store_file(conn: sqlite3.Connection, path: Path | str | None, kind: str,
               fixture_id: int | None = None) -> str:
    """Guarda (o actualiza si cambió) el contenido de `path`. No hace commit.
    Devuelve `stored`, `unchanged`, `missing` o `skipped`."""
    if not path:
        return "skipped"
    p = Path(path)
    if not p.is_file():
        return "missing"
    data = p.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    key = key_for(p)
    row = conn.execute("SELECT sha256 FROM artifact_files WHERE path = ?", (key,)).fetchone()
    if row is not None and row[0] == sha:
        return "unchanged"
    conn.execute(
        "INSERT OR REPLACE INTO artifact_files(path, kind, fixture_id, sha256, bytes, encoding, content, stored_at_utc)"
        " VALUES (?, ?, ?, ?, ?, 'zlib', ?, ?)",
        (key, kind, fixture_id, sha, len(data), zlib.compress(data, 6), _now()),
    )
    return "stored"


def store_closing(conn: sqlite3.Connection, response_path: Path | str | None,
                  fixture_id: int | None = None) -> dict[str, str]:
    """Respuesta de cierre y los `numeros_motor.json` / `catalogo_cierre.json` de su carpeta."""
    out: dict[str, str] = {}
    if not response_path:
        return out
    out["response"] = store_file(conn, response_path, "CIERRE_RESPONSE", fixture_id)
    folder = Path(response_path).parent
    for name, kind in CLOSING_SIBLINGS.items():
        out[name] = store_file(conn, folder / name, kind, fixture_id)
    return out


def store_files(db_path: Path | str, items: Iterable[tuple[Path | str | None, str, int | None]]) -> dict[str, int]:
    """Guarda varios archivos en una conexión (para quien no tiene una abierta)."""
    counts: dict[str, int] = {}
    with closing(sqlite3.connect(str(db_path))) as conn:
        ensure(conn)
        for path, kind, fid in items:
            st = store_file(conn, path, kind, fid)
            counts[st] = counts.get(st, 0) + 1
        conn.commit()
    return counts


def load_bytes(db_path: Path | str | None, path: Path | str) -> bytes | None:
    if db_path is None or not Path(db_path).is_file():
        return None
    try:
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
            row = conn.execute("SELECT encoding, content FROM artifact_files WHERE path = ?",
                               (key_for(path),)).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    encoding, content = row
    return zlib.decompress(content) if encoding == "zlib" else bytes(content)


def read_text(path: Path | str, db_path: Path | str | None = None) -> str | None:
    """Texto del archivo: disco primero y, si ya no está, la copia del ledger."""
    p = Path(path)
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        pass
    data = load_bytes(db_path, p)
    return data.decode("utf-8") if data is not None else None


def read_json(path: Path | str, db_path: Path | str | None = None) -> Any:
    text = read_text(path, db_path)
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def default_db_for_outputs(outputs_root: Path | str) -> Path:
    return Path(outputs_root) / "ledger" / "ledger.sqlite"


# ─────────────────────────────── backfill ───────────────────────────────

def backfill(db_path: Path | str, outputs_root: Path | str) -> dict[str, Any]:
    """Copia al ledger todo lo que ya referencia y sigue en disco. Idempotente."""
    counts: dict[str, dict[str, int]] = {}

    def add(kind: str, status: str) -> None:
        counts.setdefault(kind, {}).setdefault(status, 0)
        counts[kind][status] += 1

    with closing(sqlite3.connect(str(db_path))) as conn:
        ensure(conn)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "research_reports" in tables:
            for fid, path in conn.execute("SELECT fixture_id, file_path FROM research_reports").fetchall():
                add("RESEARCH_REPORT", store_file(conn, path, "RESEARCH_REPORT", fid))
        seen: set[str] = set()
        for table in ("llm_decisions", "llm_pivots"):
            if table not in tables:
                continue
            rows = conn.execute(f"SELECT fixture_id, response_path FROM {table} WHERE response_path IS NOT NULL").fetchall()
            for fid, path in rows:
                if not path or key_for(path) in seen:
                    continue
                seen.add(key_for(path))
                for name, status in store_closing(conn, path, fid).items():
                    add("CIERRE_RESPONSE" if name == "response" else CLOSING_SIBLINGS[name], status)
        folder = Path(outputs_root) / "ledger" / "final_scores"
        if folder.is_dir():
            for path in sorted(folder.glob("*/liquidacion.json")):
                fid = int(path.parent.name) if path.parent.name.isdigit() else None
                add("FINAL_SCORE", store_file(conn, path, "FINAL_SCORE", fid))
        conn.commit()
        total = conn.execute("SELECT COUNT(*), COALESCE(SUM(bytes), 0), COALESCE(SUM(LENGTH(content)), 0)"
                             " FROM artifact_files").fetchone()
    return {"por_tipo": counts, "archivos_en_bd": total[0], "bytes_originales": total[1],
            "bytes_comprimidos": total[2]}


# ─────────────────────────────── archivar corridas cerradas ───────────────────────────────

def _run_has_pending(conn: sqlite3.Connection, run_dir: Path) -> int:
    """Pivotes aún sin liquidar cuya respuesta vive en esta corrida. Los `VOID` y `NOT_SUPPORTED`
    (liquidación manual con `settle-pivot`, que no lee la corrida) no cuentan."""
    like = key_for(run_dir) + os.sep + "%"
    row = conn.execute("SELECT COUNT(*) FROM llm_pivots WHERE response_path LIKE ? "
                       "AND (result IS NULL OR result = '') AND settlement_status IS NULL", (like,)).fetchone()
    return int(row[0] or 0)


def _stored_keys(conn: sqlite3.Connection, run_dir: Path) -> set[str]:
    like = key_for(run_dir) + os.sep + "%"
    return {r[0] for r in conn.execute("SELECT path FROM artifact_files WHERE path LIKE ?", (like,))}


def archive_runs(db_path: Path | str, discovery_root: Path | str, *, older_than_days: int = 3,
                 min_bytes: int = 1024 * 1024, dry_run: bool = False,
                 today: datetime | None = None) -> dict[str, Any]:
    """Comprime en `<corrida>/_archivo_pesado.tar.gz` los archivos de más de `min_bytes` de cada corrida
    cerrada (fecha de la carpeta anterior a `older_than_days` y sin pivotes pendientes), salvo `.md`,
    la reconciliación de Bwin y los catálogos/números de cierre que el ledger aún no guarda. Verifica el
    tar antes de borrar. Si la corrida ya tiene archivo, añade otro con sufijo numérico."""
    root = Path(discovery_root)
    today = today or datetime.now(timezone.utc)
    limit = (today - timedelta(days=older_than_days)).date().isoformat()
    report: list[dict[str, Any]] = []
    with closing(sqlite3.connect(str(db_path))) as conn:
        ensure(conn)
        for run_dir in sorted(p for p in root.iterdir() if p.is_dir()):
            run_date = run_dir.name[:10]
            if run_date >= limit:
                report.append({"run": run_dir.name, "estado": "RECIENTE"})
                continue
            pending = _run_has_pending(conn, run_dir)
            if pending:
                report.append({"run": run_dir.name, "estado": "PENDIENTES", "pendientes": pending})
                continue
            stored = _stored_keys(conn, run_dir)
            files = []
            for path in sorted(run_dir.rglob("*")):
                if not path.is_file() or path.name.startswith("_archivo_pesado"):
                    continue
                if path.suffix in ARCHIVE_KEEP_SUFFIXES or path.name in ARCHIVE_KEEP_NAMES:
                    continue
                if path.name in CLOSING_SIBLINGS and key_for(path) not in stored:
                    continue
                if path.stat().st_size < min_bytes:
                    continue
                files.append(path)
            if not files:
                report.append({"run": run_dir.name, "estado": "NADA_QUE_COMPRIMIR"})
                continue
            size = sum(p.stat().st_size for p in files)
            entry = {"run": run_dir.name, "estado": "SIMULADO" if dry_run else "ARCHIVADO",
                     "archivos": len(files), "bytes": size}
            if not dry_run:
                n = 1
                tar_path = run_dir / ARCHIVE_NAME
                while tar_path.exists():
                    n += 1
                    tar_path = run_dir / ARCHIVE_NAME.replace(".tar.gz", f".{n}.tar.gz")
                rels = [str(p.relative_to(run_dir)) for p in files]
                with tarfile.open(tar_path, "w:gz") as tar:
                    for rel in rels:
                        tar.add(run_dir / rel, arcname=rel)
                with tarfile.open(tar_path, "r:gz") as tar:
                    names = set(tar.getnames())
                if names != set(rels):
                    entry["estado"] = "ERROR_TAR"
                    report.append(entry)
                    continue
                with (run_dir / ARCHIVE_LIST).open("a", encoding="utf-8") as fh:
                    for rel in rels:
                        fh.write(f"{tar_path.name}\t{rel}\n")
                for p in files:
                    p.unlink()
                entry["archivo"] = tar_path.name
                entry["bytes_tar"] = tar_path.stat().st_size
            report.append(entry)
    done = [r for r in report if r["estado"] in ("ARCHIVADO", "SIMULADO")]
    return {"limite_fecha": limit, "corridas": report,
            "archivadas": len(done), "bytes_liberables": sum(r["bytes"] for r in done)}
