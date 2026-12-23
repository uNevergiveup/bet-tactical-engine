# Prompt para el front — pick retirado por la casa (2026-12-21)

Caso: Al Riyadh–Al Hilal. El respaldo «Al Hilal Saudi FC -1 @ 1,36» existía a las 13:31 UTC y la captura de cierre
de las 14:27 ya no traía el mercado «Hándicap 1X2 (1)» (la casa lo quitó). Antes quedaba «sin cuota de cierre» sin
explicación y el botón «Captura de cierre» seguía activo.

## 1. Botón «Captura de cierre» (`hour-batch-close-capture … --json`)
El comando ya termina con un JSON único. Cuando acabe, **deja de mostrar el botón como pendiente** (estado «hecho»,
y no permitas relanzar mientras corre) y **vuelve a pedir `picks-list --json`**. En `data` de la respuesta:
- `data.retirados[]`: `{fixture_id, home, away, kind, seleccion, mercado, cuota_al_elegir, captura_cierre_utc,
  minutos_al_inicio, rehacer_posible}` → un aviso rojo por partido: «La casa retiró <seleccion> (era <cuota>)».
- `data.rehacer[]`: `{fixture_id, command, then[]}` solo para los partidos con `minutos_al_inicio >= data.margen_minimo_min`
  (15). Ahí enseña **«Volver a ejecutar este partido»**: lanza `command` (refresh `sin-xi` del partido), luego el
  `llm-export` del cierre, y el `llm-import` cuando pegues la respuesta. **No hay que repetir preselección ni research.**
- Sin margen (`rehacer_posible = false`): solo el aviso «ya no disponible, queda marcado en el histórico».
- `reason = PICKS_RETIRADOS_POR_LA_CASA` (frente a `CLOSE_CAPTURED`) y `counts.retirados`.

## 2. `picks-list --json`: campos nuevos por pick
- `estado = "RETIRADA"` y `retirado_por_la_casa = true`; `nota_retirada` (texto con la hora de la captura y la última cuota).
  **No es ganada, perdida ni nula**: píntala con una etiqueta propia («Retirado por la casa»), en gris, sin ✓/✗.
- `razonamiento`: `GANADA | PERDIDA | null`. Tras el partido dice si el análisis habría acertado (sin dinero). Enséñalo
  como dato pequeño («habría acertado»), nunca en el acierto del día ni del lote.
- `sustituido_por` (en el retirado) y `sustituye_a` (en el nuevo): `{selection_id, seleccion, mercado, cuota}`.
  Si existe sustituto, el **nuevo respaldo va arriba** como pick jugable y el retirado queda debajo, tachado, con el
  enlace «sustituido por …». Si no existe, no hay jugable.
- Partido sin sustituto: `pick_jugable = null` y `sin_pick_jugable_motivo = "RESPALDO_RETIRADO_POR_LA_CASA"` → tarjeta
  «El respaldo ya no está en la casa» con, si hay margen, el botón de volver a ejecutar.
- Un pick retirado nunca puntúa en el ranking ni es `top_pick`.

## 3. Si el pick ya se había apostado antes de que lo quitaran
La apuesta sigue siendo válida: se liquida con el resultado. `tools/ledger_cli.py settle-pivot --id N --result
ganada|perdida|nula --nota "…"` ya acepta filas retiradas y conserva el aviso. (Si quieres, un botón «Lo jugué» en la
tarjeta retirada que lance esto.)

## 4. Informes
`pivots-report` y `backup-report` traen `withdrawn` (y `withdrawn_scored`, `withdrawn_hit_rate` en el respaldo). No
entran en acierto, ROI ni CLV.
