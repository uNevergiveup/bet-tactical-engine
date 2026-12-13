# Prompt para la consola (`bet-console`) · etiqueta de necesidad de Gemini Deep Research por partido

Copia desde aquí hacia abajo y pégalo en la sesión de `bet-console`.

---

Al pulsar el botón que ejecuta `hour-batch-research` (generar encargos de investigación), la pantalla debe **pintar qué etiqueta tiene cada partido**, para que el usuario decida a cuáles gastar el límite de Gemini Deep Research. Ya no hay cupo automático: se generan los encargos de todos y la etiqueta es solo orientativa.

## Fuente de datos (no recalcules nada)
- Al terminar `hour-batch-research`, lee `hour_batches/<fecha>_<HHMM>/packets/<packet_id>/research_needs.json`. La ruta exacta sale de la línea de salida `research_needs_json: <ruta>`.
- Formato:
  `{"packet_id", "generated_at_utc", "fixtures": [{"fixture_id", "home", "away", "kickoff_madrid", "research_need", "selection_ids": []}]}`
  ya ordenado: OBLIGATORIA, OPCIONAL, NO_NECESARIA.
- Alternativa en vivo: la salida del comando trae una línea por partido:
  `NECESIDAD_GEMINI <ETIQUETA> | <fixture_id> | <local> – <visitante> | <kickoff>`.
- El mismo valor está en `prefinalistas.json` (campo `research_need` de cada candidato; si falta, vale `OPCIONAL`).

## Qué pintar
- Tras la ejecución, un panel «Investigación Gemini» con una fila por partido: `local – visitante`, hora y una **insignia**:
  - `OBLIGATORIA` → rojo/ámbar: «Necesita Deep Research».
  - `OPCIONAL` → amarillo: «Deep Research si te sobra límite».
  - `NO_NECESARIA` → gris: «Decide con ficha y motor; no gastes búsqueda».
- Ordénalas como vienen del JSON. Muestra un contador arriba: «N obligatorias · N opcionales · N no necesarias».
- Si `research_needs.json` no existe (corrida antigua), no pintes nada ni falles.
- Opcional: en la lista de lotes/partidos, la misma insignia junto al partido.

## Criterio de hecho
- Pulsar «generar investigación» muestra la insignia de cada partido del lote sin abrir archivos.
- Ningún cálculo en el front: solo lee `research_needs.json`.
