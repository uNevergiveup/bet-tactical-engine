# Consola: «Traer resultados» liquida en cuanto acaba el partido (2026-12-29)

Decisión del usuario (2026-12-29). El motor ya no espera un tiempo fijo: pregunta a API-Football desde
**1 h 45 min** después del inicio y liquida si el partido está terminado (`FT`, `AET` o `PEN`).
El comando y sus argumentos no cambian: `results-settle --confirm-external --date <día + 1> --days 2 --json`.
Solo hay campos nuevos; ninguno de los anteriores cambia de nombre ni de sentido.

## Campos nuevos de la respuesta

- `data.texto_ayuda` (texto): sustituye a «El motor liquida 3 h después del inicio; un partido sin terminar se
  queda para la próxima vez.». Pintarlo tal cual, sin copiarlo en el front:
  > Cada partido se liquida en cuanto API-Football lo da por terminado; se le pregunta desde 1 h 45 min después
  > del inicio. Si aún no ha acabado, se queda para la próxima vez que pulses «Traer resultados».
- `counts.sin_liquidar` (número): partidos ya empezados con algún pick sin liquidar.
- `counts.llamadas_api` (número): consultas gastadas en esta pulsación.
- `data.sin_liquidar` (lista, por hora de inicio). Una entrada por partido y motivo:

| Campo | Qué es |
| --- | --- |
| `fixture_id`, `partido`, `kickoff_utc` | el partido |
| `motivo` | código (tabla de abajo) |
| `texto` | frase lista para pintar: «Newport County – Shrewsbury: sigue en juego (min. 88).» |
| `reintentar` | `true` si volver a pulsar hoy puede resolverlo |
| `consultar_desde_utc` | desde cuándo se puede preguntar por él |
| `estado_api` | estado de API-Football (`2H`, `ET`, `PST`…) o `null` |
| `faltan` | en `ESPERANDO_DATOS`, qué datos faltan; si no, `[]` |
| `incluye_pick_principal` | `true` si está pendiente el pick que se juega |
| `picks` | `[{tipo, tipo_label, selection_id, mercado, seleccion}]` |

| `motivo` | Cuándo | `reintentar` |
| --- | --- | --- |
| `AUN_PRONTO` | empezó hace menos de 1 h 45 min; no se ha preguntado | sí |
| `EN_JUEGO` | sigue en juego | sí |
| `PRORROGA_O_PENALTIS` | prórroga o penaltis | sí |
| `NO_EMPEZADO` | API-Football aún no lo da por empezado | sí |
| `SUSPENDIDO` | suspendido o interrumpido | sí |
| `APLAZADO`, `ABANDONADO`, `CANCELADO`, `ADJUDICADO` | no terminó en el campo; el motor no lo liquida | no |
| `ESPERANDO_DATOS` | terminado, pero faltan estadísticas para ese pick (máximo 24 h desde el inicio) | sí |
| `REVISAR_A_MANO` | terminado y el motor no puede decidir ese pick | no |
| `EQUIPOS_NO_COINCIDEN` | el marcador guardado es de otros equipos | no |
| `SIN_MARCADOR_FINAL`, `SIN_RESPUESTA`, `ERROR_API`, `SIN_CONSULTAR` | la consulta no dio el marcador | sí |

Un motivo desconocido se pinta con su `texto`. `data.fetch.marcador_distinto` (lista de `fixture_id`): API-Football
da ahora otro marcador que el guardado; el motor no lo cambia, conviene avisar.

## Qué tocar

1. `web/src/Picks.tsx`, aviso tras «Traer resultados»: cambiar la frase fija por `data.texto_ayuda` y, debajo,
   listar `data.sin_liquidar[].texto` (primero los de `incluye_pick_principal`).
2. `MATCH_MINUTES = 115` decide cuándo un partido pasa a «terminado» y cuenta en «Traer resultados (n)». Bajarlo a
   105 solo para ese contador; `canConfirm` y la fase «en juego» se quedan en 115, porque a los 105 min casi todos
   siguen jugándose.
