# Consola: botón «Subir alineación» (2027-01-01)

Aprobado por el usuario el 2027-01-01. Uso: el once oficial ya está en SofaScore o Flashscore (suele salir 1 h
antes) y API-Football aún no lo tiene. El usuario sube la captura, revisa los 11 y 11 y actualiza **solo ese partido**
antes de pedir el cierre final. La consola no interpreta nombres: pinta lo que devuelve el motor.

Son tres pasos: **leer** (no guarda nada) → **confirmar** (guarda el once) → **actualizar** (el refresh de siempre).

## Entrada

- Una o varias capturas (`png`, `jpg`, `jpeg`, `webp`; máximo 4, 10 MB cada una) **o** texto pegado. No se mezclan.
- El servidor guarda el archivo en una carpeta suya (como `data/llm-inbox`) y pasa la ruta. El cliente nunca manda rutas.
- El partido se identifica con `--eval-dir`, `--hour`, `--date` y `--fixture-id`, igual que en `llm-import`.
- Hay que pasar las mismas imágenes (o el mismo texto) en los dos pasos: quedan guardadas como prueba.

## 1. Leer: `xi-read`

```
xi-read --eval-dir RUN --hour HH:MM --date YYYY-MM-DD --fixture-id N (--image RUTA [--image RUTA] | --text-file RUTA) --json
```

No escribe nada en el lote, no usa internet y no lleva `--confirm-external`. Tarda segundos; la primera vez puede
llegar a un minuto. Devuelve en `data`:

```json
{"estado": "REVISAR",
 "fixture_id": 1575555,
 "partido": {"local": "Braga", "visitante": "Arouca", "inicio_utc": "2026-12-05T20:30:00+00:00", "minutos_para_inicio": 58},
 "local":     {"equipo": "Braga",  "formacion": "3-4-2-1", "encontrados": 11, "jugadores": [{"id": 1, "nombre": "R. Horta"}]},
 "visitante": {"equipo": "Arouca", "formacion": "4-2-3-1", "encontrados": 10, "jugadores": [{"id": 2, "nombre": "T. Esgaio"}]},
 "no_reconocidos": [{"texto": "21 M. Flores", "nombre": "M. Flores", "lado": "visitante"}],
 "dudosos": [{"texto": "J. Silva", "opciones": [{"id": 3, "nombre": "João Silva", "lado": "local"}]}],
 "plantilla": {"local": [{"id": 1, "nombre": "R. Horta"}], "visitante": [{"id": 2, "nombre": "T. Esgaio"}]},
 "parece_probable": false,
 "avisos": [{"codigo": "FALTAN_NOMBRES", "texto": "Falta 1 titular de Arouca. Añádelo de la lista o escríbelo."}]}
```

| `data.estado` | Qué hace la pantalla |
|---|---|
| `LISTO` | 11 y 11: se puede confirmar |
| `REVISAR` | Enseña lo leído y deja corregir. «Confirmar» se activa con 11 y 11 |
| `NO_VALE` | Enseña `avisos` y pide otra captura o texto. No se puede confirmar |

- `lado` es `local`, `visitante` o `null` (no se sabe: lo elige el usuario).
- `no_reconocidos` puede traer texto que no es un jugador. Son sugerencias: nunca se añaden solas.
- `plantilla` sirve para el desplegable al corregir. También se puede escribir un nombre que no esté.
- `parece_probable: true`: la captura dice «probable» o «prevista». Aviso destacado.

## 2. Confirmar: `xi-confirm`

```
xi-confirm --eval-dir RUN --hour HH:MM --date YYYY-MM-DD --fixture-id N --file CONFIRMACION.json (--image RUTA … | --text-file RUTA) --json
```

`CONFIRMACION.json` lo escribe el servidor con lo que el usuario dejó en pantalla:

```json
{"oficial": true, "fuente": "SofaScore",
 "formacion": {"local": "3-4-2-1", "visitante": null},
 "local":     [{"id": 1, "nombre": "R. Horta"}],
 "visitante": [{"id": null, "nombre": "M. Flores"}]}
```

- Exactamente 11 por equipo. `id: null` para un nombre escrito a mano.
- `oficial` sale de una casilla **sin marcar por defecto**: «Es la alineación oficial, no la probable». Sin ella no se guarda.
- `fuente`: selector SofaScore / Flashscore / Otra (texto).
- Guarda solo ese partido. Repetirlo sustituye el once anterior. No toca el ledger y no lleva `--confirm-external`.

Si va bien (`data.estado = "GUARDADA"`):

```json
{"estado": "GUARDADA", "fixture_id": 1575555, "enlazados": 21, "sin_enlazar": ["Arouca: M. Flores"],
 "siguiente": {"command": "hour-batch-refresh", "args": ["--eval-dir", "…", "--fixture-id", "1575555", "--lineup-mode", "xi-confirmado", "--manual-lineups-json", "…", "--confirm-external"]}}
```

Si no, `data.estado = "NO_GUARDADA"` con `data.avisos`, y no cambia nada.

## 3. Actualizar

La consola lanza `data.siguiente` tal cual (`command` + `args`), como tarea en segundo plano. Este paso sí usa internet
(cuotas nuevas), por eso lleva `--confirm-external`: el botón debe decir «Confirmar y actualizar este partido».

**El pick no se vuelve a analizar solo.** Después sale el encargo de cierre con el once real y el usuario lo pasa a la IA
y guarda la respuesta, como siempre. Si ya había un cierre, el encargo pide ratificarlo o vetarlo.
Texto al terminar: «Alineación guardada. Ahora pide el cierre de este partido.»

## Códigos de aviso

`data.avisos[]` trae `codigo` y `texto`. Se pinta `texto`; `codigo` es solo para la lógica.

| `codigo` | Paso | Cuándo |
|---|---|---|
| `FALTAN_NOMBRES` / `SOBRAN_NOMBRES` | los dos | un equipo no tiene 11 |
| `OTRO_PARTIDO` | leer | casi ningún nombre es de estos equipos |
| `PLANTILLA_INCOMPLETA` | leer | el motor conoce pocos jugadores de ese equipo; habrá que escribir nombres |
| `PARECE_PROBABLE` | leer | la captura habla de alineación probable |
| `SIN_TEXTO` | leer | no se ha podido leer nada |
| `LECTOR_NO_DISPONIBLE` | leer | falla el lector de imágenes: usar texto pegado |
| `ARCHIVO_NO_VALIDO` | los dos | formato, tamaño o número de archivos |
| `PARTIDO_EMPEZADO` / `SIN_TIEMPO` | los dos | ya empezó, o faltan menos de 5 minutos |
| `PARTIDO_SIN_CANDIDATO` | los dos | el partido no está entre los elegidos de ese lote |
| `NO_ES_OFICIAL` | confirmar | falta la casilla |
| `FALTA_FUENTE` | confirmar | falta `fuente` |
| `JUGADOR_REPETIDO` / `JUGADOR_DE_OTRO_EQUIPO` | confirmar | el mismo jugador dos veces, o un `id` que no es de ese equipo |
| `CONFIRMACION_NO_VALIDA` | confirmar | el JSON no tiene la forma de arriba |

Códigos de salida: `0` = `LISTO` o `GUARDADA`; `2` = hay que revisar (lee `data`); `1` = error del motor (`reason`).
Añadir `xi-read` y `xi-confirm` a `ALLOWED_COMMANDS`. `xi-read` no escribe: no necesita bloquear otras tareas.

## Dónde va

En la tarjeta del partido, junto a «Actualizar este partido», y en el paso de actualizar cuotas del lote. Solo en partidos
elegidos que aún no han empezado.
