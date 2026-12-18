# Prompt para la consola (`bet-console`) · Selector «Fuente del informe» al pegar el research

Copia desde aquí hacia abajo y pégalo en la sesión de `bet-console`. (Reducido el 2026-12-18: la versión anterior no se llegó a aplicar y por eso ~60 % de los informes quedaron `no_declarada`.)

---

El usuario alterna Gemini Deep Research, Perplexity y DeepSeek para el research de cada prefinalista y quiere medir cuál aporta más. El backend ya guarda la fuente real, pero la pantalla no deja elegirla; hoy solo se lee la línea `fuente:` que la herramienta escribe a veces. Falta un selector, igual que el que ya existe para el analista de los cierres.

## Qué hace ya el backend (no lo recalcules)
`llm-import --stage research` acepta `--source <valor>` y devuelve en `data.fuente_real` la fuente guardada y en `data.imagenes_quitadas` las imágenes base64 que quitó. Prioridad: `--source` > línea `fuente:` del informe > `no_declarada`. `batch-list` trae `research_sources`: `{ "<fixture_id>": "<fuente_real>" }` solo de los informes ya pegados (trátalo como `{}` si falta).

## Qué añadir en «Research de cada prefinalista»
1. **Selector «Fuente del informe»** junto a la caja de pegar, con: `Gemini Deep Research`, `Perplexity`, `DeepSeek`, `Otra` (texto libre) y **«Detectar del informe»** (por defecto).
   - Si elige una opción, pasa `--source gemini|perplexity|deepseek|<texto libre>` a `llm-import`.
   - Con «Detectar del informe» **no pases `--source`**.
2. **Recuerda la última elección** durante la sesión: si pega varios informes seguidos de la misma herramienta no debe reelegir cada vez.
3. **Tras «Guardar respuesta»**, aviso: «Informe guardado · fuente: <fuente_real> · N imágenes quitadas». Si `fuente_real` es `no_declarada`, aviso ámbar: «El informe no declara su fuente; elígela en el selector y guarda otra vez».
4. **Insignia por partido** con `research_sources[<fixture_id>]` junto a «✓ Informe guardado» (p. ej. «✓ Informe guardado · DeepSeek»). Sin informe pegado, sigue «Pendiente de pegar».
5. Renombra «Investigación Gemini» → «Investigación cualitativa»; «Gemini» solo en «Deep Research si te sobra límite».

## Criterio de hecho
- Pegar sin tocar el selector un informe cuya primera línea es `fuente: DeepSeek` → «DeepSeek». Pegar el mismo eligiendo «Perplexity» → «Perplexity» (manda el selector).
- Pegar uno sin `fuente:` y con «Detectar del informe» → `no_declarada` y aviso ámbar.
- Ningún cálculo ni limpieza de texto en el front: solo `--source` y lo que devuelve el JSON.
