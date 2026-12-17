# Prompt para la consola (`bet-console`) · Selector «Analista» al cargar respuestas

Copia desde aquí hacia abajo y pégalo en la sesión de `bet-console`.

---

Al cargar una respuesta del LLM (cajas de **Preselección** y **Cierre**), la pantalla no pregunta quién la escribió. El backend entonces se queda con la firma que pone el propio modelo dentro de la respuesta, y a veces es falsa. Por ejemplo, un cierre de DeepSeek del 2026-12-14 (fixture 1548579) se firmó como `claude_code` y el ledger lo guardó así. Hace falta un selector obligatorio.

## Qué hace ya el backend (no lo cambies)
- `prematch_console.py llm-import ... --stage preseleccion|cierre --file RUTA --analyst <valor>` acepta `gemini_carbon`, `deepseek_api` o `claude_code`.
- **El selector manda**: con `--analyst`, esa firma sobrescribe la que traiga la respuesta y la marca grabada en el archivo. La respuesta devuelve `data.analista` y `data.analista_origen = "selector"`.
- Sin `--analyst`: `analista_origen` es `declarado` (lo dijo el modelo) o `no_declarado` (laguna).

## Qué cambiar
1. **Selector «Analista» obligatorio** junto a la caja de cargar o pegar la respuesta, en **Preselección** y en **Cierre**:
   - `Gemini Carbon` → `gemini_carbon`
   - `DeepSeek API` → `deepseek_api`
   - `Claude Code` → `claude_code`

   No tiene opción «Detectar» ni «Ninguno». Recuerda la última elección por etapa (localStorage). El botón «Guardar respuesta» queda deshabilitado mientras no haya analista elegido.
2. Pasa **siempre** `--analyst <valor>` a `llm-import` en esas dos etapas. Research no lo lleva: allí sigue `--source`.
3. Tras guardar, muestra «Guardado · analista: <nombre>» con `data.analista`. Si `data.analista_origen` no es `selector`, muestra un aviso ámbar: «La firma no vino del selector: vuelve a guardar eligiendo el analista».
4. Si `llm-import` devuelve `status = NEEDS_MANUAL` con `reason = INVALIDO_FORMATO`, muestra **`data.check_output`** en un bloque visible (hoy solo se ve en el JSON crudo). Ahí viene el motivo concreto, por ejemplo `PAPEL_MISMO_GUION(...)`. Mantén el selector y la caja con el texto para poder corregir y reenviar sin volver a elegir.

## Criterio de hecho
- Cargar un cierre con «DeepSeek API» → `data.analista = deepseek_api`, `analista_origen = selector`, aunque el JSON de la respuesta diga `"analista": "claude_code"`.
- Sin elegir analista no se puede guardar.
- Un cierre inválido muestra el motivo de `check_output` sin abrir el JSON crudo.
- Ningún cálculo en el front: solo pasar `--analyst` y mostrar lo que devuelve el backend.
