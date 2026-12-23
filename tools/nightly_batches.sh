#!/bin/zsh
# Wrapper sencillo para ejecutar el orquestador nocturno con el venv del proyecto
# (útil para terminal, launchd o botón del front).
set -euo pipefail
ROOT="/Users/antonio/Projects/bet-tactical-engine"
cd "$ROOT"
exec "$ROOT/.venv/bin/python" -u "$ROOT/tools/nightly_batches.py" "$@"
