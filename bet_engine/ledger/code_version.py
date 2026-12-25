"""Con qué código exacto se generó un paquete (auditoría, 2026-12-25): el commit no basta si había cambios sin
guardar encima. `current(root)` devuelve commit, número de archivos cambiados y una huella del código real."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import Any

CODE_SUFFIXES = {".py", ".json", ".sh", ".toml", ".txt"}


def _git(root: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def current(root: Path) -> dict[str, Any]:
    """`{commit, cambios_sin_guardar, archivos_cambiados, huella}`. Sin git, todo None: nunca detiene el lote."""
    empty = {"commit": None, "cambios_sin_guardar": None, "archivos_cambiados": [], "huella": None}
    commit = _git(root, "rev-parse", "HEAD")
    tracked = _git(root, "ls-files", "-z")
    others = _git(root, "ls-files", "-z", "--others", "--exclude-standard")
    changed = _git(root, "diff", "--name-only", "-z", "HEAD")
    if commit is None or tracked is None or others is None or changed is None:
        return empty

    def code(raw: str) -> set[str]:
        return {f for f in raw.split("\0") if f and Path(f).suffix in CODE_SUFFIXES
                and not f.startswith(("outputs/", "audit/", "test/", "docs/"))}

    digest = hashlib.sha256()
    for name in sorted(code(tracked) | code(others)):
        path = root / name
        body = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "BORRADO"
        digest.update(f"{name}\0{body}\n".encode())
    dirty = sorted(code(changed) | code(others))
    return {"commit": commit.strip(), "cambios_sin_guardar": len(dirty), "archivos_cambiados": dirty,
            "huella": digest.hexdigest()}
