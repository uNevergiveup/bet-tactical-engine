# Prompt para el front: ranking de picks (2026-12-13)

`prematch_steps.py picks-list --json` (y `picks_view.list_picks`) ya trae el ranking calculado en backend. No calcules nada en el front: pinta lo que llega.

## Qué hay en el JSON
Por **partido** (`matches[]`):
- `top_pick`: el mejor pick del partido `{selection_id, tipo, mercado, seleccion, cuota, puntuacion, nivel, ventaja_sobre_siguiente_pp, resumen, estado}` o `null`.
- `otros_picks`: `selection_id` de los demás, ya ordenados (trazabilidad).
- `empate_tecnico`: `true` si el top le saca menos de 3 pp al siguiente.
- `sin_pick_fiable`: `true` si ni el mejor llega a nivel AMARILLO (puntuación < 0,50).
- `ranking_partido`: `{posicion, de, es_mejor_del_dia}` entre los partidos de la pantalla (o `null` si el top ya está liquidado).
Por **pick** (`picks[]`): `ranking` o `null` (ajustes de contexto, histórico, sin cuota):
`{puntuacion, nivel (VERDE|AMARILLO|ROJO), posicion, de, es_top, seccion (TOP|TRAZABILIDAD), p_base, p_base_fuente, ev, ajustes:[{codigo, puntos}], resumen, ventaja_sobre_siguiente_pp, senales (PAQUETE|LEDGER)}`.
En la raíz: `ranking_dia` (partidos ordenados por la puntuación de su top) y `mejor_del_dia` (el primero que no es ROJO, o `null`).

## Cómo pintarlo
1. **Orden de la pantalla:** arriba una tarjeta «Mejor del día» (`mejor_del_dia`); debajo los partidos en el orden de `ranking_dia`; los partidos sin ranking, al final.
2. **Dentro de cada partido:**
   - Sección destacada con el `top_pick`: tarjeta grande, color por `nivel` (VERDE = verde, AMARILLO = ámbar, ROJO = gris con la etiqueta «sin pick fiable»), la puntuación como porcentaje y `ventaja_sobre_siguiente_pp` («+8 pp sobre el siguiente»). Si `empate_tecnico`, ponle la etiqueta «empate técnico».
   - Debajo, otra sección **«Trazabilidad»** (plegable) con el resto de `picks` que tengan `ranking`, ordenados por `ranking.posicion`, más pequeños y sin color de nivel destacado (solo un punto de color).
   - Los picks con `ranking = null` (ajuste de contexto, histórico) van aparte, como hasta ahora.
3. **Detalle al abrir un pick:** lista `ranking.ajustes` como «+2 pp respaldo», «−5 pp prop de jugador»… y `ranking.resumen`. Traduce los códigos a texto legible (`VETADO_POR_EL_CIERRE` «lo descartó el cierre», `LIQUIDACION_NO_VERIFICADA` «liquidación sin verificar en la casa», `PROP_ROL_ADVERSO` «el rol de hoy lo perjudica», `PINNACLE_EN_CONTRA` «Pinnacle lo ve más flojo», etc.).
4. **Aviso honesto:** el nivel mide fiabilidad (lo probable y poco frágil), no valor. Un VERDE no es una apuesta con ventaja; el respaldo sigue siendo el único pick jugable (`es_apuesta`).

## Medición
`.venv/bin/python tools/ledger_cli.py picks-ranking-report`: acierto y ROI plano por nivel y del mejor pick de cada partido frente al resto. Muéstralo en la pantalla de estadísticas si hay hueco.
