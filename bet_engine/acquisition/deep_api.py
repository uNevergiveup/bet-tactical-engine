"""Cliente API-Football con caché y presupuesto para la ficha del partido y la liquidación
"paper" del ledger.

La red solo se abre cuando el usuario pasa `--confirm-external` en la línea de comandos: aquí se
propaga esa aprobación explícita exactamente igual que `prematch_execution_control.confirmed_cli`
(huella de los argumentos de la CLI en PREMATCH_EXTERNAL_CONFIRMATION) y se restaura al salir.
Sin `--confirm-external` el cliente es de solo caché (offline) y nunca llama a la API.
"""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


def _fresh(base: type) -> type:
    class FreshClient(base):
        def _read_db_cache(self, *args, **kwargs):
            return None

        def _read_cache(self, *args, **kwargs):
            return None

        def _read_legacy_cache(self, *args, **kwargs):
            return None

    return FreshClient


@contextmanager
def api_client(root: Path, *, confirm_external: bool, max_calls: int,
               journal_path: Path | None = None, argv: list[str] | None = None,
               fresh: bool = False) -> Iterator[object]:
    """`fresh`: no reutiliza respuestas guardadas (sí las guarda). La caché de `fixtures` dura una hora, así que
    un partido consultado en juego seguiría «en juego» toda esa hora al volver a pedir su marcador."""
    from prematch_execution_control import digest
    from prematch_phase1 import Phase1ApiClient

    online = bool(confirm_external and max_calls > 0)
    previous = os.environ.get("PREMATCH_EXTERNAL_CONFIRMATION")
    if online:
        arguments = list(sys.argv[1:] if argv is None else argv)
        os.environ["PREMATCH_EXTERNAL_CONFIRMATION"] = digest({"explicit_cli": arguments})
    try:
        kwargs = {}
        if online:
            from config.constants import API_KEY, FOOTBALL_BASE_URL, REQUEST_TIMEOUT

            kwargs = {"key": API_KEY, "base_url": FOOTBALL_BASE_URL, "timeout": REQUEST_TIMEOUT}
        client_type = _fresh(Phase1ApiClient) if fresh and online else Phase1ApiClient
        client = client_type(Path(root) / "outputs" / ".api_football_history_cache", offline=not online,
                             max_new_calls=max_calls if online else 0, journal_path=journal_path, **kwargs)
        yield client
    finally:
        if online:
            if previous is None:
                os.environ.pop("PREMATCH_EXTERNAL_CONFIRMATION", None)
            else:
                os.environ["PREMATCH_EXTERNAL_CONFIRMATION"] = previous
