#!/usr/bin/env python3
"""Copia de seguridad verificable del ledger y de los artefactos de calibración/auditoría.

Uso: .venv/bin/python tools/backup_ledger.py --dest CARPETA_EXISTENTE [--db RUTA]

Copia el ledger con `sqlite3.Connection.backup` (consistente), `config/calibration/*.json` y
`audit/**/*.json|csv`, y escribe `MANIFEST.json` con ruta relativa, tamaño y sha256. Nunca copia
`.env*` ni `outputs/discovery`; no borra nada; aborta si la carpeta de destino ya existe.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bet_engine.ledger import store  # noqa: E402


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_forbidden(rel: Path) -> bool:
    parts = rel.parts
    return any(p.startswith(".env") or p.endswith(".env") for p in parts) or parts[:2] == ("outputs", "discovery")


def _collect(root: Path) -> list[Path]:
    files = sorted((root / "config/calibration").glob("*.json"))
    audit = root / "audit"
    if audit.is_dir():
        files += sorted(p for p in audit.rglob("*") if p.is_file() and p.suffix in (".json", ".csv"))
    return [p for p in files if not _is_forbidden(p.relative_to(root))]


def make_backup(dest: Path | str, db_path: Path | str | None = None, *, root: Path = ROOT,
                now: datetime | None = None) -> Path:
    dest = Path(dest)
    if not dest.is_dir():
        raise FileNotFoundError(f"DEST_NO_EXISTE:{dest}")
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    target = dest / f"bet-tactical-backup_{stamp}"
    if target.exists():
        raise FileExistsError(f"BACKUP_YA_EXISTE:{target}")
    target.mkdir()

    copied: list[Path] = []
    db = Path(db_path) if db_path is not None else store.default_db_path()
    if db.is_file():
        out = target / "ledger" / "ledger.sqlite"
        out.parent.mkdir(parents=True)
        with closing(sqlite3.connect(str(db))) as src, closing(sqlite3.connect(str(out))) as dst:
            src.backup(dst)
        copied.append(out)
    for src_file in _collect(root):
        out = target / src_file.relative_to(root)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, out)
        copied.append(out)

    manifest = {
        "created_utc": (now or datetime.now(timezone.utc)).isoformat(),
        "ledger_included": db.is_file(),
        "files": [
            {"path": str(p.relative_to(target)), "size": p.stat().st_size, "sha256": _sha256(p)} for p in copied
        ],
    }
    (target / "MANIFEST.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Copia de seguridad del ledger y artefactos")
    parser.add_argument("--dest", type=Path, required=True, help="Carpeta existente donde crear la copia")
    parser.add_argument("--db", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        target = make_backup(args.dest, args.db)
    except (FileNotFoundError, FileExistsError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"Copia creada: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
