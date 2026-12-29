# Contrato para la consola: volver a buscar los partidos sin enlace (2026-12-25)

Si la ventana se prepara con mucha antelación, la casa aún no ha publicado parte de los partidos y quedan como «no aparece en Bwin». El motor ya sabe repetir la búsqueda solo para ellos.

## Servidor

Añadir `bwin-scan` a `ALLOWED_COMMANDS` (`server/src/jobs.ts`). Escribe en la ventana, así que usa el bloqueo normal por `--eval-dir`. No hace falta ningún endpoint nuevo.

## Comando

`bwin-scan --eval-dir RUN --date YYYY-MM-DD --pending --confirm-external`

- Busca todos los partidos sin enlace a los que les queden al menos 45 min, **incluidos los saltados**.
- No toca los ya enlazados ni los que tienen un enlace pegado a mano (esos van por `bwin-bind` / `bwin-verify`).
- Abre un navegador oculto. Tarda varios minutos: el botón debe avisarlo. No usa API-Football.

`data` del resultado:

| Campo | Valor |
|---|---|
| `searched` | Partidos que se volvieron a buscar |
| `newly_linked` | Lista de `{fixture_id, home, away, kickoff_madrid, bwin_url}` |
| `still_unlinked` | Los que siguen sin enlace |

Si no hay nada que buscar: `status = SKIPPED`, `reason = NO_PENDING_FIXTURES`, sin `data`.

## Pantalla

En «Curar enlaces», botón «Buscar otra vez los que no tienen enlace». Al terminar: «{n} enlaces nuevos de {searched}» y releer la lista como hace «Volver a leer la lista».

Los enlazados salen solos de la lista. No hace falta borrar su marca de saltado. Los saltados que sigan sin enlace continúan saltados.

Los lotes ya preparados no cambian solos: sirve el aviso que ya existe, «ábrelo y pulsa Preparar los que faltan».

## Motivo de cada partido sin enlace (añadido el 2026-12-26)

Cada partido sin enlace trae `busqueda`, en dos sitios con el mismo formato:

- `data.sin_enlace[]` del resultado del comando: `{fixture_id, home, away, kickoff_madrid, country, league, busqueda}`.
- `pending_manual_bwin_queue.json`, en cada fila de `pending_manual`, `incomplete_search` y `conflicts`. Lo reescribe `bwin-list` (lo que lanza «Volver a leer la lista»), así que hay que lanzarlo tras la búsqueda; el motivo sigue visible al volver a entrar.

`busqueda` es `null` si la última búsqueda del partido es anterior a este cambio: mostrar «sin detalle, vuelve a buscar».

```json
{
  "motivo": "NOMBRE_NO_COINCIDE",
  "parecidos": [{
    "bwin_nombre": "Holywell Town Flint Town Utd",
    "bwin_url": "https://www.bwin.es/es/sports/eventos/holywell-town-flint-town-utd-2:7939965",
    "bwin_hora_madrid": "2026-12-26T15:30:00+01:00",
    "local_reconocido": true,
    "visitante_reconocido": false
  }],
  "bwin_url": null, "bwin_nombre": null, "bwin_hora_madrid": null
}
```

| `motivo` | Texto | ¿Se arregla a mano? |
|---|---|---|
| `NOMBRE_NO_COINCIDE` | Bwin lo llama de otra forma | Sí |
| `HORA_DISTINTA` | La hora de Bwin no coincide | Sí, comprobándola |
| `HORA_SIN_CONFIRMAR` | Bwin no mostró la hora | Sí |
| `VARIOS_POSIBLES` | Hay varios partidos posibles | Sí |
| `ERROR_AL_ABRIR` | Bwin no respondió al abrir el partido | Buscar otra vez |
| `BUSQUEDA_INCOMPLETA` | No se pudo mirar la página de su país | Buscar otra vez |
| `CATEGORIA_DISTINTA` | Es de otra categoría (femenino, juvenil o filial) | No |
| `NO_APARECE` | Se miró la página de su país o liga y no está | No |
| `PAIS_NO_ESTA_EN_BWIN` | Bwin no ofrece hoy ese país | No |

- `parecidos` (0 a 3) son pistas a la misma hora (±15 min), **nunca un enlace confirmado**: enseñar el nombre, «Abrir en Bwin» y «Usar este enlace», que rellena la casilla y sigue el camino normal (`bwin-bind` + `bwin-verify`).
- `bwin_nombre`, `bwin_url` y `bwin_hora_madrid` de primer nivel solo vienen si se llegó a abrir un partido concreto.
- Al terminar: «{n} enlaces nuevos de {searched}» y el recuento por motivo. Primero los que se arreglan a mano; los demás, plegados.
- Yo Sports no trae `busqueda`.
