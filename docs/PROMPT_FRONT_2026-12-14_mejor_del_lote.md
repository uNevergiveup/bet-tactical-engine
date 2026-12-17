# Prompt front: «Mejor del lote» en vez de «Mejor del día» (2026-12-14)

Contexto: cada lote (`packet_id`, una hora de ejecución) es ejecutable por sí solo. La tarjeta «Mejor del día» hoy muestra Atalanta – Genoa aunque ya está liquidado (acierto) y la tabla mezcla partidos de lotes distintos. Hay que agrupar por lote y destacar el mejor del lote abierto más reciente.

## Datos nuevos de `picks-list --json` (raíz)
- `lotes[]`: `{packet_id, hour_madrid, creado_utc, partidos, pendientes, estado: "ABIERTO"|"CERRADO", ranking[], mejor_del_lote}`. Ya vienen ordenados: abiertos primero (el más reciente arriba), cerrados al final.
  - `ranking[]`: partidos **pendientes** del lote ordenados por puntuación (`fixture_id, partido, kickoff_madrid, top_pick, mercado, cuota, puntuacion, nivel, posicion, es_mejor_del_lote`).
  - `mejor_del_lote`: la fila de `ranking` con `es_mejor_del_lote`, o `null` si todos son ROJO o el lote está cerrado.
- `mejor_del_lote_actual`: el `mejor_del_lote` del lote abierto más reciente (o `null`).
- Cada partido en `matches[]`: `lote` (su `packet_id`) y `ranking_partido = {posicion, de, es_mejor_del_lote}` (posición dentro de su lote; `es_mejor_del_dia` ya no va aquí).
- `ranking_dia` y `mejor_del_dia` siguen existiendo (agrupación del día, solo para una sección secundaria opcional).

## Cambios de pantalla
1. **Tarjeta superior**: título «Mejor del lote» + la hora del lote (`hour_madrid`, p. ej. «Lote 20:00»). Datos de `mejor_del_lote_actual`. Mismo contenido que hoy (partido, mercado, motivo, cuota, puntuación, nivel, «+X pp sobre el siguiente»). Si es `null`: «Sin pick fiable en este lote». Texto del ⓘ: «Mejor pick entre los partidos analizados de este lote; cambia si se analiza otro que puntúe más».
2. **Tabla**: una sección por lote, no una tabla única del día.
   - Cabecera de sección: «Lote HH:00 · N partidos · ABIERTO/CERRADO».
   - Filas ordenadas por puntuación dentro del lote; la fila `es_mejor_del_lote` con insignia «Mejor del lote». Columna Puntuación y Estado como ahora.
   - Lotes ABIERTOS arriba (el más reciente primero); al quedar CERRADO (todo liquidado) el lote se pliega y pasa a una sección «Lotes cerrados» abajo.
3. **Dinámico**: no asumir que el mejor es la primera fila ni cachear la elección; al recargar tras ejecutar otro lote o analizar otro partido, volver a leer `mejor_del_lote` (puede cambiar de partido).
4. **Resumen «Acierto del día»** (✓/×/∅, sin marcar, +u): déjalo como agregado del día, pero añade el mismo resumen por lote en la cabecera de cada sección.
5. **Sección opcional «Mejores del día»**: lista pequeña con el `mejor_del_lote` de cada lote (o `mejor_del_dia`) solo como referencia; nunca en la tarjeta principal.
6. Mantén el aviso «En papel (carril en pausa)»: sigue siendo fiabilidad, no valor ni apuesta.

## Aceptación
- Con dos lotes (17:00 y 20:00) la tarjeta muestra el mejor del de 20:00; el del de 17:00 queda en su sección.
- Un lote cuyo mejor ya está liquidado no vuelve a salir en la tarjeta superior.
- Si un lote nuevo contiene un partido con mayor puntuación que el actual mejor de ese lote, la tarjeta cambia a ese partido.
