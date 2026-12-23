"""Marca de analista en prefinalistas y cierres (decisión del usuario, 2026-12-14).

El usuario reparte la preselección (`prefinalistas.json`) y el cierre (`resultado_cierre_llm.md`) entre
**Gemini Carbon**, **DeepSeek API** y **Claude Code**. Para saber quién analiza mejor, cada respuesta lleva
su analista grabado en el propio archivo y el ledger lo copia en `shortlist_candidates`, `llm_decisions` y
`llm_pivots` (columnas `analyst` y `analyst_origin`). `tools/ledger_cli.py analysts-report` compara.

Orden para decidir el analista (`resolve`):
1. `selector`: lo que indica quien importa la respuesta (`llm-import --analyst`, selector de la consola).
2. `declarado`: lo que declara la propia respuesta (`"analista"` en la raíz de `prefinalistas.json`, en el
   bloque JSON final del cierre o una línea `analista:` en la cabecera).
3. `entorno`: el proceso corre dentro de Claude Code (`CLAUDECODE=1`): `claude_code`.
4. `no_declarado`: laguna. Se avisa y `analysts-report` la lista para cerrarla con `set-analyst`.

La marca grabada en el archivo manda en las lecturas posteriores (re-ingesta, backfill): así un archivo
importado por la consola como DeepSeek no pasa a ser de Claude Code porque Claude Code lo vuelva a validar.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

ANALYSTS = {
    "gemini_carbon": "Gemini Carbon",
    "deepseek_api": "DeepSeek API",
    "claude_code": "Claude Code",
    # 2026-12-19: Claude Code con el modelo declarado (para medir si Opus ordena mejor que Sonnet o Haiku).
    "claude_code_opus": "Claude Code · Opus",
    "claude_code_sonnet": "Claude Code · Sonnet",
    "claude_code_haiku": "Claude Code · Haiku",
}
# Analista de las filas que no escribe un LLM (shortlist automático del motor, origin = PYTHON).
ENGINE = "motor"
UNDECLARED = "no_declarado"

ORIGIN_SELECTOR = "selector"
ORIGIN_DECLARED = "declarado"
ORIGIN_ENVIRONMENT = "entorno"
ORIGIN_UNDECLARED = "no_declarado"
ORIGIN_ENGINE = "motor"

# Alias → analista canónico. Se busca primero la clave exacta y luego por contenido, en este orden.
_ALIASES: tuple[tuple[str, str], ...] = (
    ("gemini_carbon", "gemini_carbon"), ("gemini carbon", "gemini_carbon"), ("carbon", "gemini_carbon"),
    ("gemini", "gemini_carbon"), ("google", "gemini_carbon"),
    ("deepseek_api", "deepseek_api"), ("deepseek api", "deepseek_api"), ("deepseek", "deepseek_api"),
    ("deep seek", "deepseek_api"), ("deepseak", "deepseek_api"),
    ("claude_code_opus", "claude_code_opus"), ("claude code opus", "claude_code_opus"),
    ("claude_code_sonnet", "claude_code_sonnet"), ("claude code sonnet", "claude_code_sonnet"),
    ("claude_code_haiku", "claude_code_haiku"), ("claude code haiku", "claude_code_haiku"),
    ("claude_code", "claude_code"), ("claude code", "claude_code"), ("claude", "claude_code"),
    ("anthropic", "claude_code"),
)

SHORTLIST_KEYS = ("analista", "analista_origen", "analista_modelo", "analista_marcado_utc")
_HEADER_SCAN_LINES = 15
# `<!-- analista: claude_code · origen: declarado -->` (lo que graba `stamp_markdown`) o `analista: X`.
_COMMENT_RE = re.compile(r"^\s*<!--\s*analista\s*:\s*([^·\->]+?)\s*(?:·\s*origen\s*:\s*([a-z_]+)\s*)?-->\s*$",
                         re.I | re.M)
_LINE_RE = re.compile(r"^[ \t>*_`-]*analista[ \t*_`]*:[ \t*_`]*(.+?)\s*$", re.I | re.M)
_JSON_FENCE_RE = re.compile(r"```json\s*(.*?)\s*```", re.I | re.S)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize(label: Any) -> str:
    """`gemini_carbon`, `deepseek_api`, `claude_code`, `motor`; otro texto, en minúsculas y sin símbolos."""
    raw = re.sub(r"\s+", " ", str(label or "").strip().strip("*`\"' ").lower())
    if not raw or raw in {UNDECLARED, "no declarado", "none", "null", "desconocido"}:
        return UNDECLARED
    if raw in {ENGINE, "python", "engine"}:
        return ENGINE
    spaced = raw.replace("_", " ").replace("-", " ")
    for alias, canonical in _ALIASES:
        if raw == alias or spaced == alias.replace("_", " "):
            return canonical
    for alias, canonical in _ALIASES:
        if alias.replace("_", " ") in spaced:
            return canonical
    return re.sub(r"[^a-z0-9]+", "_", raw).strip("_") or UNDECLARED


def label(analyst: str | None) -> str:
    """Nombre para mostrar (`Gemini Carbon`...)."""
    key = analyst or UNDECLARED
    return ANALYSTS.get(key, {"motor": "Motor", UNDECLARED: "Sin declarar"}.get(key, key))


def environment_analyst(env: Mapping[str, str] | None = None) -> str | None:
    """`claude_code` si el proceso corre dentro de Claude Code; si no, None."""
    env = os.environ if env is None else env
    if str(env.get("CLAUDECODE") or "").strip() == "1" or env.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude_code"
    return None


def resolve(chosen: Any = None, declared: Any = None, *, env: Mapping[str, str] | None = None,
            use_environment: bool = True) -> tuple[str, str]:
    """(analista, origen) según el orden del módulo."""
    if chosen and normalize(chosen) != UNDECLARED:
        return normalize(chosen), ORIGIN_SELECTOR
    if declared and normalize(declared) != UNDECLARED:
        return normalize(declared), ORIGIN_DECLARED
    detected = environment_analyst(env) if use_environment else None
    if detected:
        return detected, ORIGIN_ENVIRONMENT
    return UNDECLARED, ORIGIN_UNDECLARED


# ─────────────────────────────── prefinalistas.json ───────────────────────────────

def shortlist_mark(doc: Any) -> tuple[str | None, str | None]:
    """(analista, origen) grabados en la raíz de un `prefinalistas.json`; (None, None) si no hay."""
    if not isinstance(doc, dict) or not doc.get("analista"):
        return None, None
    analyst = normalize(doc["analista"])
    if analyst == UNDECLARED:
        return None, None
    return analyst, str(doc.get("analista_origen") or ORIGIN_DECLARED)


def stamp_shortlist(doc: dict[str, Any], analyst: str, origin: str, *, model: Any = None,
                    now_utc: str | None = None) -> dict[str, Any]:
    """Copia del documento con la marca en la raíz (tras `packet_id`/`candidates`)."""
    out = {k: v for k, v in doc.items() if k not in SHORTLIST_KEYS}
    out["analista"] = analyst
    out["analista_origen"] = origin
    model = model if model is not None else doc.get("analista_modelo")
    if model:
        out["analista_modelo"] = str(model)
    out["analista_marcado_utc"] = now_utc or _now()
    return out


def shortlist_file_mark(path: Path | str | None) -> tuple[str | None, str | None]:
    if not path:
        return None, None
    try:
        return shortlist_mark(json.loads(Path(path).read_text(encoding="utf-8-sig")))
    except (OSError, ValueError):
        return None, None


# ─────────────────────────────── resultado_cierre_llm.md ───────────────────────────────

def markdown_mark(text: str) -> tuple[str | None, str | None]:
    """(analista, origen) del cierre: comentario grabado o línea `analista:` de la cabecera; si no, la
    clave `analista` del bloque JSON final (declarado)."""
    text = (text or "").lstrip("﻿")
    head = "\n".join(text.splitlines()[:_HEADER_SCAN_LINES])
    m = _COMMENT_RE.search(head)
    if m and normalize(m.group(1)) != UNDECLARED:
        return normalize(m.group(1)), (m.group(2) or ORIGIN_DECLARED).lower()
    m = _LINE_RE.search(head)
    if m and normalize(m.group(1)) != UNDECLARED:
        return normalize(m.group(1)), ORIGIN_DECLARED
    blocks = _JSON_FENCE_RE.findall(text)
    if blocks:
        try:
            block = json.loads(blocks[-1])
        except ValueError:
            block = None
        if isinstance(block, dict) and block.get("analista") and normalize(block["analista"]) != UNDECLARED:
            return normalize(block["analista"]), ORIGIN_DECLARED
    return None, None


def stamp_markdown(text: str, analyst: str, origin: str) -> str:
    """Pone (o sustituye) la marca como comentario HTML en la primera línea: invisible al leer el informe,
    no toca la línea `DECISIÓN` ni el bloque JSON final."""
    line = f"<!-- analista: {analyst} · origen: {origin} -->"
    lines = (text or "").lstrip("﻿").split("\n")
    for i, current in enumerate(lines[:_HEADER_SCAN_LINES]):
        if _COMMENT_RE.match(current):
            lines[i] = line
            return "\n".join(lines)
    return "\n".join([line, *lines])


def markdown_file_mark(path: Path | str | None) -> tuple[str | None, str | None]:
    if not path:
        return None, None
    try:
        return markdown_mark(Path(path).read_text(encoding="utf-8"))
    except OSError:
        return None, None


def file_mark(path: Path | str | None) -> tuple[str | None, str | None]:
    """Marca de cualquier respuesta (JSON de prefinalistas o Markdown de cierre)."""
    if not path:
        return None, None
    return shortlist_file_mark(path) if str(path).endswith(".json") else markdown_file_mark(path)


def stamp_file(path: Path | str, *, chosen: Any = None, env: Mapping[str, str] | None = None,
               use_environment: bool = True, force: bool = False, model: Any = None) -> tuple[str, str]:
    """Graba la marca en el archivo y devuelve (analista, origen).

    Una marca ya grabada se respeta salvo `chosen` (selector) o `force`. Sin nada que grabar
    (`no_declarado`) el archivo no se toca."""
    path = Path(path)
    is_json = path.suffix == ".json"
    raw = path.read_text(encoding="utf-8-sig" if is_json else "utf-8")
    if is_json:
        doc = json.loads(raw)
        existing, existing_origin = shortlist_mark(doc)
        declared = doc.get("analista") if isinstance(doc, dict) else None
    else:
        doc = None
        existing, existing_origin = markdown_mark(raw)
        declared = existing
    if existing and not chosen and not force:
        # Ya sellada (no solo declarada por el LLM): JSON con `analista_origen`, Markdown con el comentario.
        head = "\n".join(raw.splitlines()[:_HEADER_SCAN_LINES])
        if (doc.get("analista_origen") if is_json else _COMMENT_RE.search(head)):
            return existing, existing_origin or ORIGIN_DECLARED
    analyst, origin = resolve(chosen, declared, env=env, use_environment=use_environment)
    if analyst == UNDECLARED:
        return analyst, origin
    if is_json:
        stamped = stamp_shortlist(doc, analyst, origin, model=model)
        path.write_text(json.dumps(stamped, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    else:
        path.write_text(stamp_markdown(raw, analyst, origin), encoding="utf-8")
    return analyst, origin
