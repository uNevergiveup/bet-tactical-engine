#!/usr/bin/env python3
"""Graba la marca de analista en un `prefinalistas.json` o `resultado_cierre_llm.md` (2026-12-14).

Dos usos:

- Hook de Claude Code (`.claude/settings.json`, PostToolUse sobre Write/Edit/MultiEdit):
      python3 tools/stamp_analyst.py --hook < evento.json
  Si el archivo escrito es una respuesta de preselección o de cierre, lo marca como `claude_code`
  (origen `entorno`): lo escribió Claude Code, sin depender de que lo declare. Cualquier otro archivo se
  ignora. Nunca falla el hook (sale 0 siempre).

- A mano, para cerrar una laguna o corregir una marca:
      python3 tools/stamp_analyst.py --file RUTA --analista deepseek_api
  (equivale a `tools/ledger_cli.py set-analyst`, que además actualiza el ledger).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bet_engine.analytics import analyst_mark  # noqa: E402

TARGET_NAMES = ("prefinalistas.json", "resultado_cierre_llm.md")


def _hook() -> int:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    tool_input = event.get("tool_input") or {}
    response = event.get("tool_response") or {}
    path = tool_input.get("file_path") or (response.get("filePath") if isinstance(response, dict) else None)
    if not path or Path(path).name not in TARGET_NAMES or not Path(path).is_file():
        return 0
    try:
        # Una marca puesta al importar (selector de la consola / --analyst) manda: si Claude Code solo
        # corrige el formato de una respuesta de DeepSeek o Gemini, la autoría no cambia.
        _, existing_origin = analyst_mark.file_mark(path)
        if existing_origin == analyst_mark.ORIGIN_SELECTOR:
            return 0
        # Lo escribió Claude Code: es la fuente, aunque el texto declare otra cosa (p. ej. copiado de Gemini).
        analyst, _ = analyst_mark.stamp_file(path, chosen="claude_code")
        _fix_origin(Path(path), analyst, analyst_mark.ORIGIN_ENVIRONMENT)
    except Exception as exc:  # noqa: BLE001 - un hook nunca debe romper la escritura
        print(json.dumps({"systemMessage": f"stamp_analyst: no se pudo marcar {path}: {exc}"}))
        return 0
    return 0


def _fix_origin(path: Path, analyst: str, origin: str) -> None:
    """`stamp_file` con `chosen` graba origen `selector`; el hook es detección por entorno."""
    if path.suffix == ".json":
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        doc["analista_origen"] = origin
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    else:
        path.write_text(analyst_mark.stamp_markdown(path.read_text(encoding="utf-8"), analyst, origin),
                        encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--hook", action="store_true", help="Leer el evento del hook de Claude Code por stdin")
    parser.add_argument("--file", type=Path, help="Respuesta a marcar")
    parser.add_argument("--analista", help="gemini_carbon | deepseek_api | claude_code")
    args = parser.parse_args(argv)
    if args.hook:
        return _hook()
    if not args.file or not args.analista:
        parser.error("usa --hook, o --file y --analista")
    analyst, origin = analyst_mark.stamp_file(args.file, chosen=args.analista, force=True)
    print(f"{args.file}: analista={analyst} ({origin})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
