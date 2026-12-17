# Prompt para la consola (`bet-console`) · Marca de analista en preselección y cierre

Copia desde aquí hacia abajo y pégalo en la sesión de `bet-console`.

---

El usuario reparte el análisis de **prefinalistas** (preselección) y **finalistas** (cierre) entre tres analistas: **Gemini Carbon**, **DeepSeek API** y **Claude Code**. Quiere saber quién analiza mejor, sin lagunas: cada respuesta debe quedar firmada. El backend ya graba la firma en el archivo y en el ledger; la pantalla solo debe pasarla y mostrarla.

## Qué hace ya el backend (no lo recalcules)
1. `llm-import` (etapas `preseleccion` y `cierre`) acepta **`--analyst <valor>`** con `gemini_carbon`, `deepseek_api` o `claude_code` (también entiende «Gemini Carbon», «DeepSeek», «Claude Code»). Graba la firma en el archivo y la devuelve en `data.analista` y `data.analista_origen` (`selector`, `declarado`, `entorno` o `no_declarado`).
2. Sin `--analyst`, usa la firma que traiga la propia respuesta (`"analista"` en el JSON). Si tampoco la trae, queda **`no_declarado`** (laguna).
3. Lo que escribe Claude Code directamente en disco se firma solo (`claude_code`, origen `entorno`).
4. `picks-list --json` trae en cada pick **`analista`** (`gemini_carbon`, `deepseek_api`, `claude_code`, `motor` para el shortlist automático, o `no_declarado`) y `analista_origen`.
5. Informe: `tools/ledger_cli.py analysts-report --format json [--casa yosports|bwin]` → `preseleccion`, `cierre`, `picks` (por analista y tipo: `RESPALDO`, `PICK_LLM`, `PIVOT`, `PICK_SECUNDARIO`, con `liquidados`, `acierto`, `exigido`, `roi_plano`, `saldo_u`, `clv_medio`, `muestra_suficiente`), `lagunas` (filas y archivos sin firma) y `lider_respaldo`.
6. Cerrar una laguna: `tools/ledger_cli.py set-analyst --file RUTA --analista <valor>`.

## Qué cambiar en la pantalla
1. **Selector «Analista»** (obligatorio) junto a la caja de pegar la respuesta en **Preselección** y en **Cierre**: `Gemini Carbon` (`gemini_carbon`), `DeepSeek API` (`deepseek_api`), `Claude Code` (`claude_code`). Recuerda la última elección por etapa. Pasa siempre `--analyst <valor>` a `llm-import`. No hay opción «Detectar»: así no quedan lagunas.
2. Tras «Guardar respuesta», el aviso dice «Guardado · analista: <nombre>». Si `data.analista` es `no_declarado`, aviso ámbar: «Sin analista: elígelo y guarda otra vez».
3. **Insignia de analista** en cada pick de la vista de picks (prefinalista, finalista, respaldo, secundario, pivote) con `analista`: GC / DS / CC; «Motor» para `motor`; ámbar «Sin firma» para `no_declarado`.
4. **Nueva pestaña «Analistas»** con `analysts-report --format json`:
   - Tabla por analista de la preselección: lotes, candidatos, liquidados, acierto vs exigido, ROI (el motor como fila de referencia).
   - Tabla por analista y tipo de pick (el respaldo primero: es lo único que se juega): liquidados/n, acierto vs exigido, ROI, saldo en unidades, CLV; marca «muestra corta» si `muestra_suficiente` es falso.
   - Cierres por decisión e inválidos.
   - Bloque **Lagunas** con el número de filas y los archivos; botón por archivo que pide el analista y lanza `set-analyst`.
   - Línea `lider_respaldo` tal cual (dice `SIN_VEREDICTO` hasta tener 30 respaldos liquidados en dos analistas).
5. Corridas antiguas sin `analista` en los picks: trátalo como `no_declarado`, no falles.

## Criterio de hecho
- Pegar un cierre eligiendo «DeepSeek API»: el aviso dice «analista: DeepSeek API» y sus picks muestran la insignia DS.
- Pegar prefinalistas eligiendo «Gemini Carbon»: los prefinalistas de ese lote salen con GC.
- Un cierre escrito por Claude Code en disco aparece con CC sin pasar por la consola.
- La pestaña «Analistas» lista las lagunas y, tras asignarlas, el contador baja a 0.
- Ningún cálculo en el front: solo `--analyst`, `set-analyst` y lo que devuelven los JSON.
