# Front: resultado de solo lectura en «Descartados por el cierre» (2026-12-14)

Decisión: los descartados **no son picks**, así que **no llevan botón de marcar** ni cuentan en el acierto del lote,
las u/pick ni el ranking. Solo muestran qué habría pasado, para medir si el veto acertó. La liquidación es automática
(`settle-paper`); lo que no liquida solo queda «sin liquidar» y se cierra por CLI (`settle-pivot`), no desde la pantalla.

## Datos nuevos en `picks-list --json`

Cada elemento de `matches[].descartados_cierre[]`:
- `resultado_hipotetico`: `GANADA` | `PERDIDA` | `NULA` | `SIN_LIQUIDACION` | `PENDIENTE`.
- `veto_acierto`: `true` si habría perdido (el cierre acertó), `false` si habría ganado (veto erróneo), `null` si no hay resultado o es nula.

Resúmenes `{total, vetos_correctos, vetos_erroneos, sin_resultado, acierto_veto}`:
- `matches[].descartados_resumen` (por partido) y `descartados_resumen` en la raíz (todo el periodo filtrado).

## Pantalla

1. Fila de descartado: etiqueta de solo lectura a la derecha, **sin botón**, estilo gris (distinto al ✓ verde de los picks):
   - `PERDIDA` → «Veto acertado» (verde tenue) · `GANADA` → «Habría ganado» (ámbar) · `NULA` → «Nula» ·
     `PENDIENTE` → «Pendiente» · `SIN_LIQUIDACION` → «Sin liquidar».
2. Cabecera «Descartados por el cierre (N)»: añadir «Vetos acertados X/Y» con `vetos_correctos / (vetos_correctos + vetos_erroneos)`; ocultar si Y = 0.
3. No sumar estas filas a «Acierto del lote», u/pick, ni al ranking.
