# Prompt para la consola (`bet-console`) · registrar la apuesta del respaldo y su cierre

Copia desde aquí hacia abajo y pégalo en la sesión de `bet-console`.

---

El motor ya guarda las apuestas que colocas (`place-bet`, tabla `placed_bets`) y compara tu cuota con la de cierre (CLV). La pantalla **Picks** no te deja registrarlas: hay que ir a la CLI. Si ya existe un botón o formulario equivalente, reutilízalo; si no, añade, en `web/src/Picks.tsx`, `web/src/api.ts` y `server/`, un botón que lo haga sobre el **pick jugable** (`es_apuesta = true`, el respaldo) y muestre el resultado del cierre. No recalcules nada en el front.

## 1. Botón «Registrar apuesta» en el pick jugable
- Solo en el pick con `es_apuesta = true`. Si el partido ya empezó, desactívalo.
- Abre un formulario pequeño con:
  - **Cuota a la que apostaste** (obligatoria, > 1, prerrelleno con la cuota del pick, editable): es lo que importa para el CLV, porque puede ser distinta de la de la captura (ejemplo real: pick a 1,37, apostado a 1,38).
  - **Unidades** (por defecto 1) → conviértelas a `--stake-pct` con el valor de 1 u en % del bank (configurable en ajustes; el motor acepta de 0 a 3 %).
  - **Importe** (opcional).
  - **Nota** (opcional, por defecto «Respaldo jugado a <cuota> en <casa activa>»).
- Al enviar, el servidor ejecuta:
  `.venv/bin/python tools/ledger_cli.py place-bet --fixture-id <fixture_id> --selection-id <selection_id> --odd <cuota> --stake-pct <pct> [--amount <importe>] [--note "<nota>"]`
  Si usas `placed_bets.record_placed_bet` directamente, pasa los mismos parámetros. No dupliques lógica.
- Muestra los `warnings` que devuelva (`SELECCION_NO_ENCONTRADA_EN_EL_LEDGER`, `CUOTA_MUY_DISTINTA_A_LA_CAPTURADA(x)`) en amarillo, sin bloquear.
- Evita el doble registro: si ya existe una apuesta `ABIERTA` para ese `fixture_id` + `selection_id`, enséñala («Apostado a 1,38 · 1 u») en lugar del botón, con la opción de añadir otra solo tras confirmar.

## 2. Estado de la apuesta en la tarjeta del pick
- Lee `tools/ledger_cli.py placed-bets --fixture-id <id> --format json` (`bets` y `clv`). Cada apuesta trae `odd_taken`, `stake_pct`, `odd_last_seen`, `clv_pct`, `status`, `placed_at_utc`.
- En la tarjeta del pick jugable muestra una línea: **«Apostado a 1,38 · 1 u · cuota última 1,36 · CLV −1,4 %»**.
  - CLV = `odd_taken / odd_last_seen − 1`. Positivo (verde) = entraste a mejor precio que el mercado posterior; negativo (rojo) = la cuota bajó a favor del mercado.
  - Un movimiento menor del 0,5 % se muestra como «sin cambio» (gris): un tick de 1,37 a 1,38 es ruido.

## 3. Cierre del pick
- Cuando el partido tenga captura de cierre, `picks-list --json` trae por pick `cuota_cierre` y `clv_pct` (CLV frente a la cuota del análisis). Muéstralos junto a los de tu apuesta y **distingue los dos CLV**:
  - «CLV del pick» (cuota del análisis → cierre), que mide al analista;
  - «Tu CLV» (cuota a la que apostaste → cierre), que mide tu entrada.
- **No crees un botón nuevo de captura de cierre:** la consola ya tiene el paso `hour-batch-close-capture` (se activa solo en la ventana de 2 a 30 min antes del inicio). Reutilízalo. Solo comprueba que, tras ejecutarse, la tarjeta del pick refresque `cuota_cierre` y los CLV.
- Tras liquidar (`settle-paper`), cambia el estado de la tarjeta a ganada / perdida / nula con el beneficio en unidades. `placed_bets` y el pick del ledger se liquidan por separado: muestra ambos si tu cuota difiere de la del pick.

## 4. Resumen
- En la tarjeta de estado del carril (respaldo) añade «Tu CLV medio» con `clv.clv_mean`, `clv.clv_median`, `clv.positive_pct` y `clv.bets_with_clv` (n) de `placed-bets --format json`, si `bets_with_clv > 0`. Si no hay apuestas registradas, el texto «Aún no registras tus apuestas: el CLV del respaldo se mide con la cuota del análisis, no con la tuya».

## Criterio de hecho
- Registrar una apuesta a 1,38 sobre el pick jugable crea una fila `ABIERTA` en `placed_bets` y la tarjeta pasa a «Apostado a 1,38 · 1 u».
- Tras la captura de cierre (el paso que ya existe), la tarjeta enseña el CLV del pick y tu CLV por separado.
- Ningún cálculo nuevo en el front: todo sale de `place-bet`, `placed-bets --format json` y `picks-list --json`.
