"""Casa de apuestas activa de una corrida (Bwin o YoSports).

Cada corrida (``eval_dir``) trabaja con una sola casa. Se elige al empezar
(``day-run --casa yosports``) y se guarda en ``<eval_dir>/casa.json``; los pasos
siguientes (bwin-scan, odds-capture, hour-batch-*) la leen de ahí. Sin archivo
la casa es Bwin, así que las corridas antiguas no cambian.

Por compatibilidad, los artefactos conservan sus nombres históricos aunque la
casa sea YoSports: ``bwin_event_id``/``bwin_url`` guardan el ID y la URL de la
casa activa, la carpeta ``prospective_trial/bwin`` su discovery y
``cuotas_bwin_<id>.txt`` su captura (en dialecto Bwin, cabecera ``Casa:``).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

DEFAULT = "bwin"
CASAS = ("bwin", "yosports")
NOMBRES = {"bwin": "Bwin", "yosports": "YoSports"}
FILENAME = "casa.json"


class CasaError(ValueError):
    pass


def run_bookmaker(eval_dir: Path) -> str:
    path = Path(eval_dir) / FILENAME
    if not path.is_file():
        return DEFAULT
    casa = str(json.loads(path.read_text(encoding="utf-8")).get("casa") or DEFAULT)
    if casa not in CASAS:
        raise CasaError(f"CASA_DESCONOCIDA:{casa}")
    return casa


def bind_run_bookmaker(eval_dir: Path, casa: str | None) -> str:
    """Fija la casa de la corrida (si se pide) y devuelve la vigente.

    No se puede cambiar de casa en una corrida que ya tiene discovery o
    capturas: los Event ID de una casa no valen en la otra.
    """
    eval_dir = Path(eval_dir)
    current = run_bookmaker(eval_dir)
    if casa is None or casa == current and (eval_dir / FILENAME).is_file():
        return current
    if casa not in CASAS:
        raise CasaError(f"CASA_DESCONOCIDA:{casa}")
    if casa != current and _has_bookmaker_artifacts(eval_dir):
        raise CasaError(f"CASA_DISTINTA_EN_CORRIDA_EXISTENTE:{current}!={casa} (usa otra corrida o --eval-dir nuevo)")
    eval_dir.mkdir(parents=True, exist_ok=True)
    tmp = eval_dir / (FILENAME + ".tmp")
    tmp.write_text(json.dumps({"casa": casa, "fijada_utc": datetime.now(timezone.utc).isoformat()},
                              ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(eval_dir / FILENAME)
    return casa


def _has_bookmaker_artifacts(eval_dir: Path) -> bool:
    trial = eval_dir / "prospective_trial"
    return any((trial / name).is_dir() and any((trial / name).iterdir()) for name in ("bwin", "captures"))
