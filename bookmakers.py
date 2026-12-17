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


def casa_for_path(path: Path | str | None) -> str | None:
    """Casa de la corrida a la que pertenece un archivo (sube hasta el `casa.json` de su eval_dir).
    Un archivo dentro de una corrida sin `casa.json` es de Bwin (corridas antiguas); fuera de una corrida
    (sin carpeta `hour_batches`/`prospective_trial` por encima) devuelve None."""
    if not path:
        return None
    p = Path(path)
    for parent in [p, *p.parents]:
        marker = parent / FILENAME
        if marker.is_file():
            return run_bookmaker(parent)
        if (parent / "hour_batches").is_dir() or (parent / "prospective_trial").is_dir():
            return DEFAULT
    return None


# Textos para el LLM y el usuario cuando la casa activa es YoSports (decisión del usuario, 2026-12-11:
# "cuando escojo Yo Sports todo tiene que ser Yo Sports"). Los identificadores (`bwin_event_id`,
# `cuotas_bwin_<id>.txt`, `ev_bwin_vs_ref`) conservan su nombre histórico: solo cambia el texto.
YOSPORTS_NOTE = (
    "> **Casa activa: YoSports.** Las cuotas, el catálogo y los `selection_id` de este encargo son de YoSports "
    "(plataforma Kambi), aunque algunos archivos y claves conserven el nombre histórico `bwin` "
    "(`bwin_event_id`, `cuotas_bwin_<id>.txt`, `ev_bwin_vs_ref`). Habla de YoSports, no de Bwin, en tu "
    "respuesta. **Reglas de YoSports confirmadas en su reglamento (sección C, punto 14):** los props de jugador "
    "prepartido (goleador «marca N goles», tarjeta, faltas, duelos H2H) exigen que el jugador sea **titular** y se "
    "anulan si no lo es (el suplente que entra y marca **no** cuenta); tarjetas: amarilla 1, roja 2, amarilla + roja 3; "
    "solo cuentan las mostradas a jugadores en el campo. **Sin verificar en YoSports:** faltas solo cometidas "
    "salvo «a favor», entradas sin intercepciones y la fuente Opta/StatsBomb de los conteos (vienen de Bwin). "
    "En conteos (faltas, remates, entradas) trata la liquidación como no verificada y dilo si tu pick depende de ella.")

_BWIN_WORD = None


def localize_text(text: str, casa: str | None) -> str:
    """Cambia la palabra «Bwin» por el nombre de la casa activa en textos para el LLM o el usuario.
    No toca identificadores (`bwin_event_id`, `BwinMarketEvaluator`) ni rutas."""
    global _BWIN_WORD
    if casa != "yosports" or "Bwin" not in text:
        return text
    if _BWIN_WORD is None:
        import re

        _BWIN_WORD = re.compile(r"(?<![\w/.`])Bwin(?![\w`])")
    return _BWIN_WORD.sub(NOMBRES["yosports"], text)


def localize_markdown(lines: list[str], casa: str | None) -> list[str]:
    """Líneas de un markdown generado, en la casa activa. En YoSports añade el aviso tras el título."""
    if casa != "yosports":
        return lines
    out = [localize_text(str(line), casa) for line in lines]
    if len(out) > 3:
        out = [out[0], "", YOSPORTS_NOTE, *out[1:]]
    return out
