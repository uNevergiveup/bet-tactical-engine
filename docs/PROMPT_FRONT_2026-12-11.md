# Prompt para la consola (`bet-console`) · cambios del motor del 2026-12-11

Copia desde aquí hacia abajo y pégalo en la sesión de `bet-console`.

---

El motor (`bet-tactical-engine`) cambió el 2026-12-11 y la pantalla **Picks** todavía no lo refleja. Actualiza `web/src/Picks.tsx`, `web/src/api.ts` (tipos) y lo que haga falta en `server/` para mostrar lo siguiente. Todos los datos ya llegan en `picks-list --json` (`data`); no recalcules nada en el front.

## 1. Un pick jugable por partido
- Cada pick trae `es_apuesta` (boolean). Hoy solo es `true` en el **respaldo** (`tipo = "RESPALDO"`).
- En cada partido, pon el respaldo arriba y destacado como **«Pick jugable · 1 u»**, con su cuota y su semáforo.
- El resto (`SECUNDARIO`, `PIVOTE`, `PREFINALISTA`, `RESERVA`, `AUTO_MOTOR`) va debajo, en un bloque plegado **«Laboratorio (papel)»**.
- `AJUSTE_LLM` **no es un pick**: ocúltalo por defecto o muéstralo solo en el detalle, con la etiqueta «medición del analista, no se juega».
- La decisión final (`FINALISTA`, casi siempre NO_BET) se queda como línea informativa del partido.

## 2. Semáforo por pick
- Cada pick (salvo `AJUSTE_LLM` y los que vienen de prefinalistas o de la decisión final) trae `semaforo`:
  `{color: "verde"|"amarillo"|"rojo", familia_historial, etiqueta, n, aciertos, acierto, exige, beneficio_u}`.
- Muestra un punto de color junto al pick y, al pasar el ratón, el texto `etiqueta` (por ejemplo «🔴 GOALS_UNDER 5/16, exige 60%, -7.2 u»).
- Significado de los colores:
  - verde: la familia gana dinero en el historial;
  - rojo: acierta claramente menos de lo que exige su cuota;
  - amarillo: neutro o menos de 5 casos.
- Si el respaldo del partido sale en **rojo**, muestra un aviso visible: «Familia con mal historial: revisa antes de jugar».

## 3. Tabla de semáforo por familia
- `data.semaforo_familias` = lista de `{familia, color, n, aciertos, acierto, exige, beneficio_u}`, ya ordenada por `n`.
- Muéstrala en la vista **Histórico** (o en un panel lateral) con columnas Familia · Acierto · Exige la cuota · Saldo (u) y el color.
- `GOALS_UNDER` agrupa los «Menos de» de goles.

## 4. Estado del carril jugable (respaldo)
- `data.respaldo` = `{acierto, exige, liquidados, clv_medio, clv_n, por_casa: {casa: {n, wins, implied, profit}}, carril: {status, balance_units, peak_units, drawdown_units, max_drawdown_units, stop_loss_units}}`.
- Pon una tarjeta arriba de la pantalla con:
  - «Respaldo: 15/19 · acierta 79 % · exige 70 %»;
  - saldo y caída actual frente al freno de 6 u;
  - `carril.status`: si empieza por `PAUSADO`, en rojo y con el texto «vuelve a papel».
- Añade una línea por casa con `por_casa` (yosports / bwin).
- Muestra el CLV medio (`clv_medio`, n = `clv_n`) cuando haya datos.

## 5. Casa activa
- Cada partido trae `casa` (`"yosports"`, `"bwin"` o `null`) y cada pick del ledger también.
- Muestra la casa en la cabecera del partido con `CASA_NOMBRE`.
- Añade un filtro «Casa: Todas / YoSports / Bwin» que filtre partidos y tarjetas. El usuario juega en YoSports, así que ese es el valor por defecto si existe.

## 6. CLV (cuota de cierre)
- Cada pick trae `cuota_cierre` y `clv_pct`. `clv_pct` es una fracción: `0.037` = +3,7 %.
- Muéstralos como «1.41 → cierre 1.35 · CLV +4,4 %»: verde si es positivo, rojo si es negativo.
- Si `cuota_cierre` es `null`, muestra «sin cierre».

## 7. Nuevo paso «Captura de cierre»
- Comando:
  `prematch_steps.py hour-batch-close-capture --eval-dir RUN --hour HH:00 --confirm-external`
  - Opcional: `--fixture-id N` (repetible) y `--max-lead MIN` (por defecto 30).
- Se lanza entre 2 y 30 minutos antes del inicio. Vuelve a capturar las cuotas de la casa solo en los partidos con picks pendientes y deja el CLV en el ledger.
- Pon un botón «Captura de cierre» en el lote, o en el partido cuando falten ≤ 30 min, que lo lance como job con `startJob`/`waitJob`, como «Traer resultados», y refresque los picks al terminar.
- `llm-import` ya devuelve en `next_action` la sugerencia de este paso.
- La salida es texto (no hay modo `--json` específico): muestra el log del job, con líneas del tipo «RESPALDO Menos de 4,5 @ 1.41 → cierre 1.38 · CLV +2.2 %».

## 8. Rechazos nuevos al importar un cierre
`llm-import` puede devolver `INVALIDO_FORMATO` con estos motivos. Muéstralos legibles en la fila «Formato inválido»:
- ~~`PAPEL_UNDER_GOLES`~~ y ~~`PAPEL_CUOTA_ALTA`~~: **eliminados el 2026-12-13**; ya no se rechazan «Menos de» de goles ni cuotas altas. Si el front los mostraba, ya no llegan.
- `SECUNDARIO_PROP_NO_GOLEADOR`: un secundario de jugador que no es goleador.
- `PAPEL_MISMO_GUION`: dos picks del mismo guion (goles, resultado, córners…). Hay que dejar uno.

La salida OK de `check-cierre-decision` incluye además una línea `SEMÁFORO …`, que puedes enseñar tal cual.

## Criterios de aceptación
- Con el ledger actual, Aurora–Blooming (fixture 1654200) muestra:
  - casa YoSports;
  - «Pick jugable · 1 u: Menos de 4,5 @ 1.41» con punto rojo y el aviso;
  - el secundario «Club Aurora @ 1.22» con punto verde, dentro de «Laboratorio»;
  - sin AJUSTE_LLM visible.
- La tarjeta del respaldo dice «JUGABLE a 1 u» y muestra la línea por casa.
- Los tipos de `api.ts` incluyen los campos nuevos. No se rompe nada si faltan, porque los ledgers antiguos no los traen.
