# Prompt para la consola (`bet-console`) · «Investigación cualitativa» con la fuente real del informe

Copia desde aquí hacia abajo y pégalo en la sesión de `bet-console`.

---

El usuario ya no usa solo Gemini Deep Research para el research de cada prefinalista: alterna Gemini, Perplexity y DeepSeek. Hasta ahora todo se guardaba como «Gemini», así que no se podía medir qué fuente aporta más. El backend (`llm-import --stage research`) ya hace dos cosas nuevas; la pantalla debe usarlas.

## Qué hace ya el backend (no lo recalcules)
1. **Quita las imágenes** del informe al guardarlo (los exports de Gemini traen imágenes en base64 que ocupaban hasta el 90 % del archivo). La respuesta JSON de `llm-import` trae `data.imagenes_quitadas`.
2. **Guarda la fuente real** en la cabecera del informe (`fuente_real: gemini|perplexity|deepseek|no_declarada|…`) y la devuelve en `data.fuente_real`. Orden de prioridad: argumento `--source` > línea `fuente:` que el propio informe declara (el encargo se lo pide a la herramienta) > `no_declarada`.
3. El estado de cada lote (`batch-list`) ahora trae, además de `research_requests` / `research_responses` / `research_pending`, el campo **`research_sources`**: `{ "<fixture_id>": "<fuente_real>" }` solo para los informes ya pegados.

El nombre del archivo en disco sigue siendo `gemini_<evento>_focused.md` (es el hueco interno que leen el refresh y la auditoría); no lo muestres ni dependas de él.

## Qué cambiar en la pantalla «Research de cada prefinalista»
1. **Renombra los textos**: «Investigación Gemini» → «Investigación cualitativa». La etiqueta de necesidad (`OBLIGATORIA` / `OPCIONAL` / `NO_NECESARIA`) sigue igual, pero ya no digas «Gemini» salvo en «Deep Research si te sobra límite».
2. **Selector «Fuente del informe»** junto a la caja de pegar el informe, con opciones: `Gemini Deep Research`, `Perplexity`, `DeepSeek`, `Otra` (texto libre) y **«Detectar del informe» (por defecto)**.
   - Si el usuario elige una opción, pasa `--source <valor>` a `llm-import` (valores: `gemini`, `perplexity`, `deepseek`, o el texto libre).
   - Si deja «Detectar del informe», **no pases `--source`**: el backend lee la línea `fuente:` que ya lleva el informe.
3. **Tras «Guardar respuesta»** muestra en el aviso: «Informe guardado · fuente: <fuente_real> · N imágenes quitadas» (con `data.fuente_real` y `data.imagenes_quitadas`). Si `fuente_real` es `no_declarada`, avisa en ámbar: «El informe no declara su fuente; elígela en el selector y guarda otra vez».
4. **Insignia por partido**: en cada fila muestra la fuente de `research_sources[<fixture_id>]` junto a «✓ Informe guardado» (por ejemplo «✓ Informe guardado · DeepSeek»). Sin informe pegado, sigue «Pendiente de pegar».
5. Corridas antiguas sin `research_sources`: no falles, trátalo como `{}`.

## Criterio de hecho
- Pegar un informe de Gemini con imágenes incrustadas y guardarlo: el aviso dice cuántas imágenes se quitaron y el archivo ya no contiene `base64`.
- Pegar un informe sin elegir fuente, cuya primera línea es `fuente: DeepSeek`: queda «DeepSeek». Pegar el mismo eligiendo «Perplexity» en el selector: queda «Perplexity» (manda el selector).
- Pegar uno sin `fuente:` y sin selector: queda `no_declarada` y se avisa.
- Ningún cálculo ni limpieza de texto en el front: solo `--source` y lo que devuelve el JSON.
