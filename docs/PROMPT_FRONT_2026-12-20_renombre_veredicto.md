# Prompt para el front (bet-console) — renombre de etiquetas (2026-12-20)

## Problema

«Decisión final» sonaba a «lo que hay que apostar». En realidad es el **veredicto de valor** del cierre sobre el
candidato de la preselección (`PICK`, `PICK_LLM`, `NO_BET`…) y casi siempre es `NO_BET`. Lo que se juega con dinero
es el **respaldo** (1 u fija). El texto confundía las dos cosas.

## Cambio (solo textos; las claves y los datos no cambian)

El backend ya devuelve las etiquetas nuevas en `tipo_label`. **Las claves `tipo` siguen igual** (`FINALISTA`,
`RESPALDO`, `PICK_LLM`…): no hay que tocar filtros, ordenación ni lógica.

| `tipo` | Antes | Ahora |
|---|---|---|
| `FINALISTA` | Decisión final | **Veredicto de valor** |
| `PICK_LLM` | Pick LLM | **Pick LLM (con valor)** |
| `RESPALDO` | Respaldo (jugable, 1 u) | **Respaldo · pick jugable (1 u)** |

Resto de tipos sin cambios (Prefinalista, Reserva, Secundario (solo papel), Pivote en papel, Propuesta del motor,
Ajuste de contexto, Prefinalista solo en papel).

## Qué revisar en el front (todos los puntos con texto fijo)

1. **Chips de filtro** de «Todos los picks»: «Decisión final» → «Veredicto de valor». El filtro por defecto sigue siendo «Respaldo».
2. **Panel lateral del partido**: la sección «Decisión final» pasa a «Veredicto de valor», con un ⓘ: «Responde si el
   candidato de la preselección tiene valor frente a la cuota (EV ≥ +3 % y ≥ +2 pp de contexto fuera de precio). Casi
   siempre es NO BET. No es lo que se apuesta».
3. **Tarjeta «Se juega»** (pick jugable): sin cambios de lógica; su etiqueta pasa a «Respaldo · pick jugable (1 u)» y
   debe ser la única que se pinte en grande.
4. **Badges** de la lista y de `tambien_como`: usa `tipo_label` del backend, no una tabla propia. Si hay una tabla
   fija en el front, sustitúyela por la de arriba.
5. **Tooltips, cabeceras de tabla, textos vacíos y exportaciones (CSV/copiar)** que contengan «Decisión final»: buscar
   la cadena en todo el código del front (incluidos i18n y tests de snapshot) y reemplazarla.
6. **Estados del veredicto** (`NO_BET`, `PICK_LLM`, `SOLO_CANDIDATO_EXPLORATORIO`…): sin cambios; solo cambia el
   título de la sección que los contiene.
7. **Ayuda o leyenda** (si existe): añade una línea «Veredicto de valor = ¿hay ventaja frente al precio?; Respaldo =
   la selección más probable, la única que se juega».

## Fuera de alcance

Claves de la API, nombres de campo, el ledger y los informes (`pivots-report`, `analysts-report`) no cambian.
