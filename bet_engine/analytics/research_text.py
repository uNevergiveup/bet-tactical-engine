"""Limpieza y trazabilidad de los informes de investigación cualitativa (2026-12-13).

- `strip_images`: deja el informe en texto puro. Los exports de Gemini Deep Research traen imágenes
  incrustadas en base64 (hasta el 90 % del archivo, 1 MB para ~90 KB de texto) que no aportan nada al
  cierre y encarecen cada lectura.
- `clean_links`: repara los enlaces que el chat de DeepSeek estropea al copiar (2026-12-28): negritas dentro
  de la dirección y direcciones duplicadas `https://[www.x.com](https://www.x.com)`.
- `normalize_source` / `declared_source` / `set_source_header`: la fuente real del informe (Gemini,
  Perplexity, DeepSeek...) se guarda en la cabecera como `fuente_real:`. El nombre del archivo y el campo
  `provider: gemini` siguen siendo el *hueco* del paquete (lo leen la auditoría, el refresh y el ledger);
  la fuente real viaja aparte.
"""
from __future__ import annotations

import re
from typing import Any

# `![alt](data:image/png;base64,....)` y `![alt](https://...)`
_MD_INLINE_IMAGE = re.compile(r"!\[[^\]]*\]\((?:<[^>]*>|[^)\s]*)(?:\s+\"[^\"]*\")?\)")
# `![alt][ref]` / `![][image1]` (referencia a una definición al final del archivo)
_MD_REF_IMAGE = re.compile(r"!\[[^\]]*\]\[[^\]]*\]")
# `[image1]: <data:image/png;base64,....>` (definición de la referencia, típica de Gemini)
_REF_DEFINITION_DATA = re.compile(r"^[ \t]*\[[^\]]+\]:[ \t]*<?data:image/[^\s>]+>?[ \t]*$", re.M)
# data URI suelta
_DATA_URI = re.compile(r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=_-]+")
# `<img ...>`
_HTML_IMG = re.compile(r"<img\b[^>]*>", re.I)

# `](https://[www.x.com/a](https://www.x.com/a))`: el destino lleva dentro otro enlace completo
_NESTED_LINK = re.compile(r"\]\(\s*https?://\[[^\]\n]*\]\(\s*(https?://[^\s)]+)\s*\)\s*\)", re.I)
_NESTED_MARK = "](\x00"  # marca interna: ese enlace venía duplicado (se cuenta una sola vez)

CANONICAL_SOURCES = {
    "gemini": "gemini", "gemini deep research": "gemini", "deep research": "gemini", "google gemini": "gemini",
    "perplexity": "perplexity", "perplexity ai": "perplexity", "pplx": "perplexity",
    "deepseek": "deepseek", "deep seek": "deepseek", "deepseek web": "deepseek",
    "chatgpt": "chatgpt", "openai": "chatgpt", "gpt": "chatgpt", "codex": "chatgpt",
    "claude": "claude", "anthropic": "claude",
    "grok": "grok", "copilot": "copilot",
}
SOURCE_UNDECLARED = "no_declarada"
SOURCE_KEY = "fuente_real"
# Tolera la decoración Markdown que meten los LLM (`**fuente:** X`, `- fuente: X`).
_SOURCE_LINE = re.compile(r"^[ \t>*_`-]*(?:fuente_real|fuente|source)[ \t*_`]*:[ \t*_`]*(.+?)\s*$", re.I | re.M)
_SOURCE_SCAN_LINES = 15  # solo la cabecera: una línea `Fuente: BBC` del cuerpo no es la fuente del informe


def strip_images(text: str) -> tuple[str, dict[str, int]]:
    """Quita imágenes del Markdown. Devuelve (texto limpio, {"imagenes": n, "caracteres": c})."""
    original = len(text)
    count = 0

    def _drop(pattern: re.Pattern[str], value: str, repl: str = "") -> str:
        nonlocal count
        value, n = pattern.subn(repl, value)
        count += n
        return value

    out = _drop(_MD_INLINE_IMAGE, text)
    out = _drop(_MD_REF_IMAGE, out)
    out = _drop(_REF_DEFINITION_DATA, out)
    out = _drop(_HTML_IMG, out)
    out = _drop(_DATA_URI, out)
    # Líneas que quedaron vacías por la limpieza: no dejes huecos de más de una línea en blanco.
    out = re.sub(r"\n{4,}", "\n\n\n", out)
    return out, {"imagenes": count, "caracteres": max(original - len(out), 0)}


def clean_links(text: str) -> tuple[str, int]:
    """Repara enlaces estropeados al copiar. Devuelve (texto, enlaces reparados). No inventa ni completa direcciones."""
    fixed = 0

    def _unbold(match: re.Match[str]) -> str:
        nonlocal fixed
        url = match.group(2).replace("**", "")
        nested = match.group(0).startswith(_NESTED_MARK)
        if nested or url != match.group(2):
            fixed += 1
        return "](" + url if nested else match.group(1) + url

    out = _NESTED_LINK.sub(lambda m: f"{_NESTED_MARK}{m.group(1)})", text)
    out = re.sub(rf"({re.escape(_NESTED_MARK)}|\]\(\s*<?)(https?://[^\s)>]+)", _unbold, out, flags=re.I)
    return out, fixed


def normalize_source(label: Any) -> str:
    """Etiqueta canónica: `gemini`, `perplexity`, `deepseek`... Si no se reconoce, el texto en minúsculas sin símbolos."""
    raw = re.sub(r"\s+", " ", str(label or "").strip().lower())
    if not raw:
        return SOURCE_UNDECLARED
    if raw in CANONICAL_SOURCES:
        return CANONICAL_SOURCES[raw]
    for key, value in CANONICAL_SOURCES.items():
        if key in raw:
            return value
    slug = re.sub(r"[^a-z0-9]+", "_", raw).strip("_")
    return slug or SOURCE_UNDECLARED


def declared_source(text: str) -> str | None:
    """Fuente declarada en la cabecera (`fuente_real:`) o, si no, en una línea `fuente:` / `source:` del inicio."""
    head = "\n".join(text.lstrip("\ufeff").splitlines()[:_SOURCE_SCAN_LINES])
    matches = list(_SOURCE_LINE.finditer(head))
    if not matches:
        return None
    # `fuente_real:` manda sobre `fuente:` / `source:`; entre iguales, la primera.
    best = next((m for m in matches if "fuente_real" in m.group(0).lower()), matches[0])
    return normalize_source(best.group(1).strip("*` "))


def set_source_header(text: str, source: str) -> str:
    """Pone/actualiza `fuente_real: <source>` justo tras la cabecera de metadatos del informe."""
    source = normalize_source(source)
    line = f"{SOURCE_KEY}: {source}"
    lines = text.lstrip("\ufeff").split("\n")
    # Sustituye la que ya haya en la cabecera inicial.
    for i, current in enumerate(lines[:40]):
        if re.match(rf"^{SOURCE_KEY}\s*:", current, re.I):
            lines[i] = line
            return "\n".join(lines)
    # Inserta tras el último `clave: valor` contiguo del arranque; si no hay cabecera, al principio.
    header_re = re.compile(r"^[a-z_]+:\s*\S.*$")
    end = 0
    for i, current in enumerate(lines):
        if header_re.match(current):
            end = i + 1
        elif current.strip() == "" and end == 0:
            continue
        else:
            break
    lines.insert(end, line)
    return "\n".join(lines)
