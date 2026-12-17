# Prompt para la consola (`bet-console`) · sección «Mantenimiento de ligas» (2026-12-16)

Copia desde aquí hacia abajo y pégalo en la sesión de `bet-console`.

---

El motor (`bet-tactical-engine`) tiene dos comandos nuevos para revisar las competiciones aceptadas en el pasado y descartar las que nunca aparecen en la casa (ligas de países poco conocidos que siempre quedan en «partido no disponible»). Crea una pantalla nueva **«Mantenimiento de ligas»** (entrada propia en el menú, junto a Picks/Lotes). No cambies nada más.

## 1. Leer: `league-maintenance` (solo lectura, sin red, rápido)

```bash
python3 prematch_steps.py league-maintenance --json
```

El objeto está en `data` del resultado (`steps[0].data` o `data`, igual que `picks-list`):

- `corridas_analizadas`, `umbrales` (texto para mostrar bajo la tabla) y `totales` (`competiciones`, `activas`, `descartadas`, `SUGERIR_DESCARTE`, `REVISAR`, `SIN_DATOS`, `OK`, `CONSERVADA`, `DESCARTADA`).
- `paises`: lista para el filtro.
- `competiciones[]`, una por liga, ya ordenada (sugeridas primero):
  `league_id`, `pais`, `nombre`, `tipo_label` (Liga, Copa nacional…), `nivel_nacional`, `genero`, `temporadas`, `estado` (`ACTIVA`|`DESCARTADA`), `sugerencia`, `motivo_sugerencia`, `restaurable`, `mantenimiento` (`{decision:"KEEP", at, note}` o null) y `cobertura`:
  `fixtures_vistos`, `con_evento`, `sin_evento`, `tasa_evento` (0–1), `corridas`, `corridas_con_evento`, `ultima_vista`, `ultimo_evento`, `por_casa` (`{bwin:{vistos,con_evento}, yosports:{…}}`). `cobertura` es `null` si la liga nunca ha salido.

`con_evento` = el escaneo encontró el partido en la casa (`bwin_state = VERIFIED`); `sin_evento` = `PENDING_MANUAL / NOT_FOUND_IN_SCANNED_PAGES`.

## 2. Pantalla

1. **Cabecera**: tarjetas con `activas`, `descartadas`, `SUGERIR_DESCARTE`, `REVISAR`. Texto: «Basado en N corridas guardadas».
2. **Filtros**: pestañas `Sugeridas` (SUGERIR_DESCARTE + REVISAR, por defecto), `Activas`, `Descartadas`, `Todas`; selector de país; buscador por nombre/país; selector de tipo.
3. **Tabla** (una fila por liga): casilla de selección · país · liga · tipo · «Vistos / En la casa» (`con_evento` de `fixtures_vistos`, con barra de `tasa_evento`) · corridas · última vez vista · chip de `sugerencia` (rojo SUGERIR_DESCARTE, ámbar REVISAR, gris SIN_DATOS, verde OK/CONSERVADA, neutro DESCARTADA) con `motivo_sugerencia` en el tooltip. Detalle desplegable con `por_casa`, temporadas y `evidencia`.
4. **Barra de acciones sobre la selección** (varias ligas a la vez):
   - Pestañas Sugeridas/Activas: **Descartar** (rojo) y **Conservar** (neutro).
   - Pestaña Descartadas: **Reactivar**.
   - Botón rápido «Seleccionar todas las sugeridas para descartar» (solo marca la casilla; no ejecuta).

## 3. Escribir: `league-maintenance-apply`

```bash
python3 prematch_steps.py league-maintenance-apply --action descartar --league-id 411 415 423 --evidence "<motivo>" --json
python3 prematch_steps.py league-maintenance-apply --action conservar --league-id 399 --evidence "<nota opcional>" --json
python3 prematch_steps.py league-maintenance-apply --action reactivar --league-id 411 --json
# reactivar una descartada antigua que no guardó sus entradas originales:
python3 prematch_steps.py league-maintenance-apply --action reactivar --league-id 698 --tier 1 --evidence "<motivo>" --json
```

- `--league-id` admite varios ids: se aplican en **una sola escritura y atómica** (si uno falla no se toca ninguno).
- `descartar` exige `--evidence`. Texto por defecto editable: `Sin partidos en la casa (N de M)`. Excluye la liga en todas las temporadas, también las futuras, y la guarda para poder restaurarla.
- `reactivar` restaura las entradas originales (`restaurable: true`). Si `restaurable` es `false` (las 9 descartadas antes de hoy), pide al usuario elegir nivel (1ª, 2ª, Copa, Amistoso) y envía `--tier`.
- `conservar` marca «revisada, la quiero»: la liga deja de sugerirse. Sigue activa.
- Errores (en `error`, mostrar tal cual): `ALREADY_DISCARDED:<id>`, `NOT_DISCARDED:<id>`, `LEAGUE_ID_NOT_IN_REGISTRY:<id>`, `EVIDENCE_REQUIRED`, `TIER_REQUIRED_NO_SAVED_ENTRIES:<id>`, `DISCARDED_CANNOT_BE_KEPT:<id>`.
- Tras éxito, vuelve a llamar a `league-maintenance --json` y repinta; no muevas filas a mano.

## 4. Confirmación para «Descartar»

Diálogo antes de ejecutar: «Se descartarán **N ligas** (lista de las 5 primeras y «y M más»). Dejan de buscarse en la casa y de aparecer en REVIEW, en esta temporada y en las futuras. Se pueden reactivar desde la pestaña Descartadas. ¿Descartar?». Botones «Descartar» y «Cancelar». Pide el motivo en un campo (opcional, con el texto por defecto).

## 5. Qué no debes hacer

- No ejecutes `league-maintenance-apply` sin el clic del usuario ni descartes «las sugeridas» automáticamente: la sugerencia es solo una sugerencia.
- No edites `config/competition_registry.json` desde el front: lo escribe el comando.
- No uses `registry-add` en esta pantalla (es para competiciones nuevas en REVIEW).
- Una liga sin datos (`SIN_DATOS`) no es candidata a descartar: puede ser que aún no haya jugado en las corridas guardadas. Muéstralo así.

## 6. Nota para el usuario (aviso en pantalla)

Tras descartar, la siguiente corrida de `day-run`/`phase1-run` ya no busca esas ligas (el filtro se rehace solo al cambiar el registro). Los partidos de corridas ya hechas no cambian.

## 7. Verificación

1. Abre la pantalla: pestaña Sugeridas con ~14 SUGERIR_DESCARTE (Camerún, Benín, Ghana, Burkina Faso, Senegal, Sudán…).
2. Descarta una de prueba, comprueba que pasa a Descartadas y que `config/competition_registry.json` la tiene con `"type": "DISCARDED"` y `"restore"`.
3. Reactívala y comprueba que vuelven sus entradas originales.
