# Contrato para la consola y la web pública (correcciones de la auditoría, 2026-12-25)

El motor ya devuelve todo lo que sigue. Nada de esto obliga a cambiar la consola ni la web para que sigan funcionando: los campos son nuevos y los que existían conservan su nombre.

## 1. Consola (`bet-console`)

### 1.1 Freno del respaldo: `picks-list --json` → `respaldo.carril` y `pick_jugable.carril`

| Campo | Valor |
|---|---|
| `state` | `JUGABLE`, `RETENIDO` o `PAUSADO` |
| `playable` | `true` solo si es `JUGABLE` |
| `status` | Texto listo para mostrar. En `RETENIDO` y `PAUSADO` empieza por «PAUSADO», como ya espera `Picks.tsx` |
| `paused_since_utc`, `drawdown_at_pause_units` | Desde cuándo y con qué caída se paró |
| `in_play`, `drawdown_if_in_play_lost` | Partidos empezados sin liquidar y caída si se pierden |
| `last_review_utc` | Última vez que el usuario lo reactivó |

`pick_jugable.unidades` vale `0` con el freno puesto.

**Pantalla:** con `PAUSADO`, botón «Reactivar» que pida un motivo y una confirmación. Con `RETENIDO`, sin botón: el texto dice que hay que traer resultados.

**Servidor:** endpoint nuevo `POST /api/lane/resume` con `{ "note": "…" }`, que lanza `tools/ledger_cli.py lane-resume --note <note> --confirm`. Código 0 = reactivado; código 1 = la línea «✗ …» trae el motivo. Estado suelto: `lane-status` (JSON).

### 1.2 Motivos nuevos en `sin_pick_jugable_motivo`

- `RESPALDO_DESCARTADO_EN_CIERRE`: «El último análisis descartó el pick». El motivo está en `nota_descarte` del pick con `descartado_por_cierre: true`.
- `RESPALDO_FUERA_DE_PLAZO`: «Se registró con el partido empezado: no cuenta». El pick lleva `fuera_de_plazo: true`.

### 1.3 Tus apuestas: `placed-bets --format json`

Cada apuesta trae `resultado` (`GANADA`, `PERDIDA`, `NULA`, `PENDIENTE`), `unidades` e `importe_resultado`. La raíz trae `saldo`: `registradas`, `resueltas`, `ganadas`, `perdidas`, `nulas`, `pendientes`, `unidades`, `acierto`, `acierto_exigido`, `roi`.

**Servidor:** `listBets` en `bets.ts` devuelve hoy solo `bets` y `clv`; hay que añadir `saldo`.

**Pantalla:** dos saldos separados, «Tus apuestas» y «Todos los picks a 1 unidad».

### 1.4 Coste de la cuota

Cada pick trae `coste_pct` (número o `null` en los anteriores al 25-12). Texto: «Pagas de más: 5,2 %». Solo informa.

### 1.5 Quitar el puesto destacado del lote

No acierta más que elegir al azar. Quitar «Mayor puntuación» y ordenar los picks por hora de inicio. El motor sigue guardando `primero_guardado` para medirlo: no se borra ningún campo.

### 1.6 Cómo terminó la noche: `outputs/logs/nightly/estado.json`

`fecha`, `terminado_madrid`, `resultado`, `detalle`, `requiere_atencion`, `corrida`, `lotes`, `saltados`, `sin_cuotas`, `sin_enlace`. Con `requiere_atencion: true`, banda de aviso con `detalle`. El archivo no existe hasta la primera noche.

En `outputs/logs/close_auto/estado.json` hay un campo nuevo, `sin_captura_24h`: ids de partidos que empezaron sin cuota de cierre.

### 1.7 Cobertura del lote: `lote.json` → `cobertura`

`en_franja`, `en_lote` y `fuera` (`fixture_id`, `partido`, `liga`, `motivo`). Siempre `en_franja = en_lote + fuera`.

## 2. Web pública (`bet-public`)

`historial.json`, campos nuevos:

- `excluidos.fuera_de_plazo`: número de partidos retirados porque el pick entró en el registro con el partido empezado.
- `resumen_principal.roi_margen`: margen de error del ROI al 95 % (0,1183 = ±11,8 puntos). `null` con menos de 2 picks.
- La etiqueta del pick pasa de «Pick principal (jugado, 1 unidad)» a «Pick principal, calculado a 1 unidad».

Textos que cambiar:

| Archivo | Hoy | Propuesta |
|---|---|---|
| `src/App.tsx:112` | «un pick principal, el único que se juega, siempre a 1 unidad» | «un pick principal. Las cuentas suponen 1 unidad en cada uno; no significa que se apostaran todos» |
| `src/Faq.tsx:95` | «¿Por qué solo se juega el pick principal?» | «¿Por qué solo cuenta el pick principal?» |
| `src/Faq.tsx:98` | «Es lo único que se juega y lo único que se publica aquí» | «Es lo único que se publica aquí» |
| `src/Panels.tsx:161` | «por unidad jugada» | «por unidad» |

Junto al ROI: «±11,8 puntos: con esta muestra todavía no se distingue de cero». Mostrarlo solo si `roi_margen` es mayor que el ROI en valor absoluto.

Nota visible si `excluidos.fuera_de_plazo` es mayor que 0: «No contamos 3 partidos porque el pick quedó registrado después del inicio».
