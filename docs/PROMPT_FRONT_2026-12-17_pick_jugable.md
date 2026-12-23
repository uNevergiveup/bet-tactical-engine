# Prompt para el front (bet-console) — el pick jugable en grande (2026-12-17)

## Problema

En Midtjylland–Hajduk (Conference League, 2026-12-17) la tarjeta grande «Por qué este pick» y la
«Puntuación del ranking» enseñaban el `top_pick` del ranking: un **pivote en papel** («1er equipo en marcar →
Midtjylland @1,41»). El pick que se juega era el **respaldo** («Equipo con más córners → Midtjylland @1,42»),
y aparecía más abajo en una tarjeta pequeña. El usuario jugó el pivote (0-0, perdido); el respaldo ganó (7-2).

Además el ranking ponía primero al pivote por un fallo de base (1/cuota con el margen dentro), ya corregido en el
backend: ahora el respaldo de ese partido queda primero. Aun así, el ranking mide **fiabilidad** y puede volver
a poner arriba un pick en papel: la pantalla no debe confundir nunca «el más fiable» con «el que se juega».

## Datos nuevos en `picks-list --json` (por partido, en `matches[]`)

```json
"pick_jugable": {
  "selection_id": "…", "tipo": "RESPALDO", "tipo_label": "…",
  "mercado": "Equipo con más córners | Tiempo reglamentario", "seleccion": "Midtjylland",
  "cuota": 1.42, "motivo": "…", "estado": "PENDIENTE|GANADA|PERDIDA|NULA",
  "puntuacion": 0.66, "nivel": "VERDE|AMARILLO|ROJO", "resumen": "base 64% (…) · …",
  "unidades": 1.0,
  "carril": {"status": "JUGABLE a 1 u (…)" | "PAUSADO (…)", "drawdown_units": 5.2, …}
},
"top_es_jugable": true,
"sin_pick_jugable_motivo": null | "SIN_RESPALDO_VIGENTE"
```

## Qué pintar

1. **Arriba del detalle del partido, una sola tarjeta grande «Se juega»** con `pick_jugable`: mercado, selección y
   cuota en tipografía grande, «1 u» y el `motivo` (las viñetas de «Por qué este pick» salen de aquí, no del
   `top_pick`). Badge del nivel (VERDE/AMARILLO/ROJO). Si `carril.status` empieza por «PAUSADO», la tarjeta dice «Respaldo
   en papel: carril pausado por el freno de −6 u» y no muestra «1 u».
2. Si `pick_jugable` es `null`: tarjeta grande «Hoy no se juega nada en este partido» (sin respaldo vigente).
   Nunca promocionar en su lugar el `top_pick`.
3. **La tarjeta «Puntuación del ranking»** se queda debajo, más pequeña. Si `top_es_jugable = true`, se funde con
   la tarjeta «Se juega» (no repetir la selección). Si es `false`, título «Más fiable en papel — no se juega»
   con el tipo del pick (pivote, secundario…) en un badge gris.
4. En la lista de abajo (Respaldo, Secundario, Trazabilidad…), cada pick que no sea `es_apuesta` lleva el badge
   «papel» y no repite la tarjeta grande. El respaldo de la lista lleva «Se juega» en vez de «se juega a 1 u».
5. En la lista de partidos y en «Mejor del lote», enseñar también el `pick_jugable` de cada partido (no solo el
   `top_pick`), con el mismo rótulo «Se juega».

No cambia ningún pick, stake ni decisión: es solo presentación.
