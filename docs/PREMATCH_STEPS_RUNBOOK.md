# PREMATCH por lotes horarios con `prematch_steps.py`

## 1. Primera corrida y siguientes elecciones

Ejecuta desde la raíz del repositorio. La primera fase usa la fecha civil de Madrid y crea una corrida nueva. Una hora de fin anterior al inicio remite al día siguiente.

```bash
PY=.venv/bin/python
"$PY" prematch_steps.py phase1-run --start 15:00 --end 03:00 --confirm-external
```

La salida muestra la carpeta de la corrida y `ranking_fase1.md`. Para recuperar la primera corrida de la fecha después de cerrar la terminal, usa el selector explícito. `--show-run` devuelve solo la ruta. Para corridas guardadas fuera de `outputs/discovery/`, usa su `--eval-dir`.

```bash
RUN=$("$PY" prematch_steps.py phase1-list --first-run --show-run)
"$PY" prematch_steps.py phase1-list --eval-dir "$RUN" --exclude-fixture-id "$FID"
"$PY" prematch_steps.py phase1-list --eval-dir "$RUN" --min-lead 60 \
  --exclude-fixture-id "$FID" --exclude-fixture-id "$SECOND_FID"
```

Se puede fijar la fecha Madrid con `--first-run --date YYYY-MM-DD`. La fecha corresponde al inicio de la ventana original, también cuando esta cruza medianoche. El listado usa la huella del histórico enlazada por el ranking y la reconciliación Bwin local de esa corrida. `segunda_eleccion.md` conserva el puesto estadístico y muestra las mismas filas por hora de inicio. Indica ventana original, consulta en Europe/Madrid, margen y exclusiones por prioridad. Entre los elegibles deportivos cuenta primero la exclusión manual, después horario/estado, vínculo sin verificar y ausencia del ranking. Por defecto exige 120 minutos. La recuperación y el listado funcionan sin red.

Las etapas individuales siguen disponibles con el mismo `--eval-dir`.

| Etapa | Comando u opciones | Artefacto principal dentro del RUN |
|---|---|---|
| Descubrimiento | `discover --date YYYY-MM-DD --start 15:00 --end 03:00` | `fixtures.json` con ventana y auditoría |
| Filtro deportivo | `filter --policy top-tier-and-senior-cups` | `fixtures_major.json` y `league_filter_review.json` |
| Identidad Bwin | `bwin-scan --confirm-external`, o `bwin-scan --no-browser` para solo reconciliar lo guardado. `bwin-scan --pending --confirm-external` repite la búsqueda solo de los partidos sin enlace (saltados incluidos; los enlazados y los pegados a mano no se tocan) | `prospective_trial/bwin/bwin_discovery.json` y `bwin_scan_reconciliation.json` |
| Cola Bwin | `bwin-list --include-verified` | `prospective_trial/bwin/pending_manual_bwin_queue.json` |
| Histórico | `stats-fetch`, o `stats-fetch --fixture-id "$FID"` para un objetivo | `prospective_trial/enriched/preselection.json` |
| Patrones | `patterns` | `prospective_trial/tactical/tactical_signal_engine.json` |
| Estado | `status` | `steps/status.md` |

## 2. Fixture omitido o reclasificado

La primera corrida intenta vincular automáticamente los fixtures. La vía manual se usa para los cruces que quedan pendientes. Trabaja siempre sobre el mismo `RUN`.

Para un bloque de clubes ya elegibles, `bwin-bind` registra los pares fixture–URL. En zsh puedes guardar sus argumentos `--fixture-id ID` en un array y pasarlo como `"${fixtures[@]}"` a `bwin-verify` y `stats-fetch`. Ejecuta las etapas en este orden.

1. `bwin-verify --confirm-external` comprueba en Bwin los vínculos del bloque.
2. `bwin-list --include-verified` actualiza `steps/bwin_list.md` con los estados de vinculación.
3. `stats-fetch` añade el histórico ausente de los fixtures verificados del bloque con margen suficiente. Con el mismo filtro conserva el histórico existente.
4. `patterns` recalcula el ranking con el histórico actualizado.
5. `phase1-list --min-lead 45` publica en `segunda_eleccion.md` la lista con vínculo verificado, puesto en el ranking y al menos 45 minutos de margen.

```bash
"$PY" prematch_steps.py fixture-update --eval-dir "$RUN" --fixture-id "$FID"
"$PY" prematch_steps.py fixture-update --eval-dir "$RUN" --fixture-id "$FID" --apply
```

La primera llamada diagnostica sin escribir. Muestra clasificación actual y propuesta, identidad Bwin y Event ID observado, presencia en el histórico, divergencia con el filtro y presencia en el ranking. `--apply` activa las correcciones locales. Si cambia la clasificación, conserva la versión anterior del filtro y actualiza solo la fila objetivo. Los vínculos verificados se reutilizan. Un Event ID observado con hora sin acreditar queda pendiente de verificación. Cada acción consulta su propio margen.

Si la cola contiene un vínculo pendiente y se conoce el Event ID observado, se puede resolver la URL real desde el catálogo local y verificarla explícitamente.

```bash
"$PY" prematch_steps.py bwin-bind --eval-dir "$RUN" --fixture-id "$FID" --event-id "$EID"
"$PY" prematch_steps.py bwin-verify --eval-dir "$RUN" --fixture-id "$FID" --confirm-external
"$PY" prematch_steps.py fixture-update --eval-dir "$RUN" --fixture-id "$FID" --apply --confirm-external
```

`--confirm-external` con `fixture-update` permite intentar el escaneo individual y adquirir únicamente el histórico ausente del fixture. Cuando cambia la huella del filtro, se comprueban la procedencia del histórico en ese RUN y la identidad completa de cada fila reutilizada. Se guarda el histórico anterior con su huella y se registra la huella de origen de cada fila conservada. Una vez incorporado el fixture, el ranking se regenera localmente y la versión anterior se archiva. Si solo falta la fila del ranking y el histórico sigue vigente, basta la regeneración local.

## 3. Selección, captura y expediente base

### Pasada comercial por hora y cierre de prefinalistas

Usa el mismo `RUN` con vínculos Bwin verificados e histórico. `--hour 14:00`
abarca los kickoffs de 14:00 a 15:59 en Europe/Madrid, dentro de la ventana
original. La fecha se obtiene del RUN. Si la hora se repite en una ventana de
varios días, indica `--date YYYY-MM-DD`. Si un fixture verificado aún carece de
histórico, la pasada lo deja identificado. Añade ese histórico con
`stats-fetch --eval-dir "$RUN" --fixture-id "$FID"` y actualiza `patterns`.

```bash
"$PY" prematch_steps.py hour-batch-prepare --eval-dir "$RUN" --hour 14:00 --confirm-external
```

**Desde la jornada del 2026-12-24** la ventana es 12:00–04:00 y los lotes son fijos: 12:00, 14:00, 16:00,
18:00, 20:00 (dos horas cada uno) y 22:00, que llega hasta las 04:00 inclusive. Otra hora se rechaza con
`HOUR_NOT_IN_BATCH_GRID`. El horario de jornadas anteriores está en `anteriores` de
`config/prematch_windows.json`; para ellas (15:00–03:00) vale lo que sigue.

`--hour` crea un tramo de dos horas civiles hasta las 22:59. Los lotes que
empiezan a las 23:00, 00:00, 01:00 o 02:00 cubren el resto de la ventana
original hasta las 03:00, con límite final exclusivo. Esto permite iniciar una
sola pasada nocturna a las 23:00 y capturar todos los partidos restantes.

- `--hour 14:00`: 14:00–15:59.
- `--hour 16:00`: 16:00–17:59.
- `--hour 21:00`: 21:00–22:59.
- `--hour 22:00`: 22:00–23:59.
- `--hour 23:00`: 23:00–02:59.
- `--hour 00:00`: 00:00–02:59 del día civil siguiente.
- `--hour 01:00`: 01:00–02:59.
- `--hour 02:00`: 02:00–02:59.

El paquete registra `hour_madrid` y `batch_end_madrid`. Al cruzar medianoche,
la fecha se resuelve desde la ventana del RUN; usa `--date` únicamente si una
ventana excepcional hace ambigua la misma hora civil.

Esta acción toma una captura por fixture con margen suficiente, conserva los
manifiestos y continúa si un evento falla. Una nueva ejecución reutiliza las
capturas válidas y vuelve a intentar los pendientes. `--confirm-external`
autoriza la adquisición Bwin. Si se omite, la pasada usa las capturas existentes.

#### Horario de refresh y pivotes en papel del LLM (2026-12-05)

**Cuándo lanzar el refresh.** Tras escribir `prefinalistas.json`:

```bash
"$PY" prematch_steps.py hour-batch-schedule --eval-dir "$RUN" --hour 00:00 --shortlist "$PREFINALISTAS"
```

Imprime por partido, en hora de Madrid, el modo y la hora (también al final de `hour-batch-research`):

- `requires_confirmed_xi: false` → `sin-xi` cuando quieras; ideal antes de T-45, **límite duro T-5 (antes T-30; decisión del usuario, 2026-12-20)**
  (pasado ese margen el refresh devuelve `CIERRE_OPERATIVO | MODEL_LEAD_BELOW_5`).
- `requires_confirmed_xi: true` → `xi-confirmado` desde T-75 (consulta el XI a API-Football), ideal
  hacia T-45. El código admite hasta T-5, pero si a T-20 API-Football aún no publica el XI, descártalo:
  no queda tiempo para el cierre y la apuesta. SofaScore suele publicar antes que API-Football.

**Sin XI, el motor ya ve todas las cuotas.** Antes, en `sin-xi`, el pipeline recortaba el mapa de
cuotas a las claves del candidato y el resto del informe salía `NO_ODDS` (y sin devig, por faltar
la cuota contraria). Ahora todas conservan su cuota; solo las claves independientes del XI pueden
acabar `PICK_ACCIONABLE`.

**Pivotes en papel.** Si el cierre lee mejor otro mercado del catálogo que el candidato del motor,
lo declara en el bloque JSON como `"paper_pivots": [{"selection_id": "...", "reason": "..."}]`
(máx. 3). Nunca lleva stake ni altera la regla de monotonía.

1. `check-cierre-decision --cierre-json ...` los cruza con `catalogo_cierre.json` y los guarda en la
   tabla `llm_pivots` con la cuota de ese momento y la `p_model` del motor.
2. `tools/ledger_cli.py settle-paper [--fetch-scores --confirm-external]` los liquida y calcula el CLV
   contra la última captura posterior al pivote.
3. `tools/ledger_cli.py pivots-report` resume acierto, ROI plano y CLV. Con ≥ 50 liquidados, ≥ 30 con
   cuota de cierre y ROI y CLV medios positivos marca `LISTO_PARA_REVISION`; habilitar un carril con
   stake es decisión del usuario, nunca automática.
4. `tools/ledger_cli.py odds-bands [--split-model] [--min-p-model 0.70] [--family F] [--since FECHA]`
   compara, por tramo de cuota, el acierto real de las observaciones liquidadas con la probabilidad
   que exige la cuota (1/cuota) y da el ROI plano. Responde a "¿compensa apostar a lo muy probable
   aunque el motor no vea valor?". Al añadirlo (2026-12-07, ~67 partidos) todos los tramos daban ROI
   negativo, también 1.20–1.59, y las filas con p del motor ≥ 70 % acertaban menos de lo que exigía
   su cuota. Las filas son todo el catálogo en papel, con varias por partido: mira la columna `partidos`.

#### Alcance en la preselección, ajuste del LLM siempre medido y `en_precio` (2026-12-06)

Auditoría del lote 2026-12-06 16:00 (cuatro NO BET, todos correctos): los prefinalistas eran
exploratorios, tres sin stake posible del motor y pidiendo 4,7–5,6 pp de contexto para un PICK_LLM,
cifra que nadie veía hasta el cierre; el contexto del LLM salía equilibrado (neto −1 a +1 pp), con
hechos que la cuota ya recogía, y en un NO_BET no se guardaba, así que no había forma de medirlo.

- **P2 · Alcance en `hour-batch-prepare`.** Cada opción de `lote.json` lleva `numeros_preseleccion`
  (`ancla`, `fuente`, `ev_ancla`, `pp_para_pick_llm`, `puede_tener_stake_motor`,
  `stake_motor_autorizado`), con la misma regla de ancla que `numeros_motor.json` en el cierre
  (`engine_numbers.preselection_numbers`). `lote_evidencia.json` (Fase 1) no lo incluye. El encargo,
  en la Fase 2, lista por partido las opciones más cercanas a un PICK_LLM y fija la regla: un
  prefinalista sin stake autorizado por el motor debe pedir ≤ `PRESELECTION_MAX_PP` (+4 pp) y su
  `exploratory_reason` dice qué hecho no recogido por la cuota los cubriría. Que la familia esté
  calibrada no basta (el motor autorizó 2 de 668 GOALS_FT). `hour-batch-research`/`refresh` avisan
  (sin bloquear) de los prefinalistas fuera de alcance.
- **P1 · `AJUSTE_LLM`.** Con `selection_id` y `context_factors`, `check-cierre-decision
  --cierre-json` registra el ajuste también en NO_BET/SOLO_CANDIDATO_EXPLORATORIO en `llm_pivots`
  (`kind = AJUSTE_LLM`, `p_anchor`, `context_pp`, `p_llm` = ancla + ajuste; sin stake). Repetir el
  check actualiza el ajuste y conserva la cuota del primer registro. `settle-paper` lo liquida y
  `pivots-report` añade la sección de ajustes: Brier del ancla frente al ancla ajustada y acierto
  de dirección sobre los liquidados con pp ≠ 0; con ≥ 50 dice si el contexto mejora al ancla (bajar
  o no el umbral del PICK_LLM es decisión del usuario). Los ajustes no entran en ROI/CLV de picks.
- **P3 · `en_precio`.** Cada factor: `{"factor", "pp", "evidence", "en_precio": true|false}`. Con
  `true` cuenta 0 pp (se guarda `pp_declarado`) y el check lo avisa. Obligatorio en PICK_LLM; en
  NO_BET, si falta, se toma como `false` con aviso (las respuestas antiguas siguen validando).

#### Liquidación de córners, tarjetas y mitades (2026-12-06, P7)

Hasta P7 solo se liquidaban goles a tiempo completo: córners, tarjetas y 1.ª/2.ª parte quedaban
`NOT_SUPPORTED`, nunca se podían calibrar y un PICK_LLM o un pivote sobre ellos no se medía.
`settle-paper` ahora también liquida (`bet_engine/markets/stats_settlement.py`):

- **Mitades** (GOALS_H1/H2, GOALS_TEAM_H1/H2, 1X2_H1/H2, DOUBLE_CHANCE_H1/H2, BTTS_H1/H2, DNB_H1)
  con el marcador al descanso; la 2.ª parte es final − descanso.
- **Córners FT** (total, por equipo, ambos equipos N+, equipo con más) y **tarjetas FT** (total, por
  equipo, ambos equipos N+, más tarjetas) con amarilla = 1 y roja = 2. Solo partidos en FT (con
  prórroga no: las estadísticas la incluyen). Si hay rojas, la segunda amarilla puede estar contada
  o no por API-Football: se liquida solo si las dos lecturas dan lo mismo; si no, `NOT_SUPPORTED`.
- Los datos salen sin red de `bet_engine/ledger/match_facts.py`: el `liquidacion.json` de
  `final_scores` (desde P7 `fetch-scores` guarda `match_summary` con descanso y córners/tarjetas
  por equipo), la caché `outputs/.api_football_history_cache/fixtures/` o `api_fixture_stats`. Si
  el marcador de la fuente no coincide con el final usado, no se liquida.
- Las filas antiguas `NOT_SUPPORTED` de estas familias se reintentan en cada `settle-paper`
  (`resettled`); los pivotes y PICK_LLM de `llm_pivots` también.

Siguen sin liquidar: córners y tarjetas por mitades (no hay estadística por mitad), tarjeta roja
sí/no, hándicaps, resultado exacto y props de jugador.

Para ver cuándo una familia nueva tiene datos frente a Bwin (solo lectura):

```bash
PYTHONPATH=. .venv/bin/python tools/update_market_benchmark.py --all-families --dry-run
```

Primera pasada (2026-12-06, copia previa en `outputs/ledger/backups/ledger_pre_p7_2026-12-06.sqlite`):
2.483 observaciones reliquidadas. Córners totales 24 partidos (modelo ≈ mercado, sin veredicto),
GOALS_H1 y BTTS_H1 sin ventaja; tarjetas sin p del modelo hasta el 2026-12-06 (`card_model`).

#### Mercados derivados de goles (2026-12-06, P8 fase 1)

Antes de P8, unos 400 tipos de encabezado de Bwin que salen del marcador ("Parte con más goles",
"Margen de victoria", "Descanso/Final", "X gana sin recibir goles", "Doble oportunidad y goles",
"Multigol", "Par/Impar"…) se guardaban como `UNMAPPED_COMMERCIAL_MARKET`: sin clave, sin ancla y sin
liquidación. Ahora `bet_engine/markets/goal_derived.py` les da familia y clave `gd_*` (25
familias) con una sola regla por clave, función del marcador final y del descanso, que sirve para
las tres cosas:

- **Clasificar** (`bwin_catalog`, `parse_bwin_odds_txt`): literal de Bwin + nombres del evento; lo
  dudoso no se clasifica (falla cerrado).
- **Modelar** (`bwin_evaluator`, sección 5a): grilla FT de Dixon-Coles para lo que depende del
  final; lo que depende de mitades usa grilla de 1.ª parte × grilla de 2.ª parte con
  λ₂ = λ_FT − λ_H1 por equipo (mitades independientes, supuesto declarado). Misma banda y n
  efectivo que GOALS_FT. Salen como exploratorios con ancla: sin stake del motor.
- **Quitar margen**: los grupos que forman una partición exacta (una y solo una opción gana; se
  comprueba enumerando marcadores) se desmarginan con su propio mercado, no con el de dos vías.
  Los mercados de muchas vías llevan 10–27 % de margen.
- **Liquidar** (`stats_settlement.settle_any`): con final y descanso; sin descanso, lo que depende
  de mitades queda `NOT_SUPPORTED`. "X no cuenta" devuelve la apuesta si gana el equipo excluido.

**Fase 2 (minutos y desarrollo, `bet_engine/markets/minute_derived.py`, claves `md_*`)**: total de
goles y goles de un equipo entre el 00:00–15:00 / 15:01–30:00 / 30:01–descanso, equipo que marca más
en ese tramo, resultado al min. 15/30/60/75, "Desarrollo del partido", "Empieza perdiendo y gana" y
"Cualquier equipo gana tras haber ido perdiendo".

- **Datos**: `match_summary.goals` (lado, minuto, descuento) desde los eventos de API-Football en
  caché, sin penaltis fallados ni prórroga; si los goles no cuadran con el marcador, no hay línea.
- **Modelo**: λ de cada equipo por parte repartida en tramos de 15' con el reparto medio de 3.459
  partidos de la caché (`SHARES_H1`/`SHARES_H2`); lo que depende del orden de los goles se calcula
  exacto (por tramo, goles Poisson y cada uno del local con probabilidad λl/(λl+λv)). Sin reparto
  propio por equipo todavía. Banda: λ escaladas por la banda de GOALS_FT.
- **Liquidación**: API-Football da el minuto, no el segundo. Un gol en el minuto que contiene una
  frontera (16', 31', 61', 76') o dos goles de equipos distintos en el mismo minuto se prueban en
  todas sus lecturas: solo se liquida si todas coinciden. "Empieza perdiendo y gana" se liquida solo
  si "recibió el primer gol y ganó" y "fue por detrás y ganó" dan lo mismo. Solo partidos en FT.
- Primera pasada (copia previa `ledger_pre_p8f2_2026-12-06.sqlite`): 1.706 filas reclasificadas
  (incluye "2 o más goles se marcan en la 1.ª/2.ª parte", derivado de goles), 1.025 liquidadas y
  11 sin liquidar por ambigüedad real; ningún grupo con más o menos de un ganador.

**Fase 3 (córners y tarjetas por mitad, `bet_engine/markets/half_stats_markets.py`, claves `hs_*`)**:
"Parte con más córners" (partido y equipo), "Número de córners - 1.ª/2.ª parte (0-6 o más)",
córners par/impar por mitad, "Equipo con más córners" (90', 1.ª y 2.ª) y "Más tarjetas", además de
las líneas que ya existían sin modelo ni liquidación (`CORNERS_TOTAL_H1/H2`, `CORNERS_TEAM_H1/H2`,
`CARDS_H1_MATCH`).

- **Datos**: `fixtures/statistics?fixture=<id>&half=true` (comprobado el 2026-12-06) trae
  `statistics_1h`/`statistics_2h` por equipo. Tabla `api_fixture_stats_half` del ledger
  (`bet_engine/ledger/half_stats.py`), con `corners_ok`/`cards_ok` = 1.ª + 2.ª cuadran con el
  partido (en tarjetas se admite la 2.ª amarilla de una expulsión, que en las mitades sí cuenta).
- **Presupuesto (aprobado por el usuario el 2026-12-06)**: `hour-batch-prepare --confirm-external`
  pide, antes de valorar, hasta 10 partidos jugados del ledger con mercados de mitad (liquidar) y el
  historial de los equipos del lote (≈13–20 llamadas por partido sin caché): por defecto
  20 × partidos + 10, ajustable con `--half-stats-calls` (0 = no pedir).
- **Modelo**: distribución a 90' de córners/tarjetas del motor, repartida entre mitades por
  adelgazamiento binomial con la fracción de 1.ª parte de cada equipo (lo suyo y lo que concede el
  rival, hasta 10 partidos, encogido hacia la media: 47,4 % de córners y 36 % de amarillas en la
  1.ª). Contra 822 partidos: "Parte con más córners" 37/50/13 % previsto frente a 36/50/14 % real;
  "6 o más córners en la 1.ª" 30 % frente a 31 %. Sin historial del equipo: media general
  (`HALF_SHARE_LEAGUE_ONLY`).
- **Liquidación**: solo partidos en FT y con datos por mitad coherentes; tarjetas con el intervalo
  de P7. "1.º córner" sigue fuera (API-Football no da eventos de córner).

Comandos manuales (prepare ya lo hace solo con `--confirm-external`):

```bash
PYTHONPATH=. .venv/bin/python tools/fetch_half_stats.py --ledger --pending --dry-run
```

```bash
PYTHONPATH=. .venv/bin/python tools/fetch_half_stats.py --ledger --pending --max-calls 60 --confirm-external
```

Primera pasada (copia previa `ledger_pre_p8f3_2026-12-06.sqlite`): 816 partidos ya tenían mitades
en la caché; 35 llamadas nuevas para el ledger (todas con datos); 933 filas reclasificadas y 1.013
liquidadas (486 reintentos de líneas de mitad antiguas); ningún grupo con más o menos de un ganador.

Fuera de P8: córners/tarjetas por tramo de minutos, "1.º córner" y props (primer goleador, jugador
que marca primero). Plan: `docs/PLAN_P8_MERCADOS_DERIVADOS.md`.

Reclasificar el histórico desde el literal (sin scraping; reabre los `NOT_SUPPORTED` para que
`settle-paper` los liquide):

```bash
PYTHONPATH=. .venv/bin/python tools/reclassify_goal_derived.py --dry-run
```

```bash
PYTHONPATH=. .venv/bin/python tools/reclassify_goal_derived.py
```

```bash
PYTHONPATH=. .venv/bin/python tools/ledger_cli.py settle-paper
```

Medida frente a Bwin: `update_market_benchmark.py --all-families` usa para las familias de
partición un Brier multiclase (suma sobre las opciones del mismo mercado) frente al precio sin
margen. Las filas antiguas no tienen p del modelo: solo cuentan los lotes desde el 2026-12-06.

Primera pasada (copia previa en `outputs/ledger/backups/ledger_pre_p8_2026-12-06.sqlite`): 9.598
observaciones reclasificadas, 6.057 reabiertas; `settle-paper` liquidó 6.019 (38 nulas, 29 sin
soporte) y 1 pivote.

#### Cierre tras el research, calibración contra el mercado e higiene de datos (2026-12-06, P4–P6)

- **P4 · Decidir tras el research; T-75 solo veta.** El refresh `sin-xi` va **ya**, en cuanto se
  pega el research (límite duro T-30). Si un refresh posterior (`auto`/`xi-confirmado`) encuentra
  en el mismo paquete un `resultado_cierre_llm.md` válido de ese partido, el encargo empieza con
  "## 0. Cierre anticipado ya hecho: modo solo-veto": ratificar la misma decisión y `selection_id`
  o vetar por XI/precio; no buscar mercado nuevo (`prematch_hour_batch._previous_close`).
- **P5 · Calibración contra el precio de Bwin.** `bet_engine/markets/market_benchmark.py` compara,
  sobre observaciones liquidadas del ledger (solo ligas), el Brier del modelo con el de la cuota de
  apertura sin margen, por pares de dos vías, con IC 95 % por bootstrap por partido. Se guarda en el
  bloque `market_comparison` del artefacto con:

  ```bash
  python tools/update_market_benchmark.py
  ```

  `calibration_accreditation` solo baja niveles: con ≥ 30 partidos y SIN_VENTAJA → NO_ACREDITADA
  (`SIN_VENTAJA_VS_MERCADO`); ACREDITADA exige VENTAJA_SIGNIFICATIVA. A 2026-12-06 GOALS_FT queda
  NO_ACREDITADA (Brier modelo 0,1681 frente a mercado 0,1671, 38 partidos): su ancla pasa a ser
  MERCADO_SIN_MARGEN+DATOS y no hay vía de stake del motor. Reejecuta el comando tras cada
  `settle-paper` grande; `generate_calibration_artifact.py` conserva el bloque.
- **P6 · Higiene.** (a) Un informe cuya cabecera declara un `generated_at_utc` posterior a la hora
  en que se guardó el archivo (+5 min) sigue aceptado, pero queda datado por la recepción
  (`timestamp_status = RECEIPT_BOUND_PREMATCH`, aviso `PROVIDER_TIMESTAMP_AFTER_RECEIPT`); un
  `analysis_cutoff` igual al kickoff no cuenta. (b) La ficha marca `XG_ATIPICO` (xG ≥ 4 de un equipo)
  y lo deja fuera de las medias de xG. (c) `v_resultados_completos.es_ultimo_paquete = 1` marca el
  último paquete de cada candidato: filtra por él al medir acierto o ROI si repetiste prepare.

#### PICK_LLM y XI manual desde SofaScore/Flashscore (2026-12-05)

**PICK_LLM.** El cierre puede dar un pick propio sobre cualquier selección de
`catalogo_cierre.json` aunque el motor le ponga stake 0 (p. ej. ambos marcan sin
calibración). Bloque: `"decision": "PICK_LLM"`, `"stake_pct": 0.0`,
`"context_factors": [{"factor": "...", "pp": +2.0, "evidence": "...", "en_precio": false}]`.

Desde 2026-12-06 el analista no escribe probabilidades: el refresh deja
`refresh/<REFRESH_ID>/<FIXTURE_ID>/numeros_motor.json` con, por selección con precio
verificado, cuota, equilibrio, mercado sin margen, p del motor (banda, calibración),
estado de la política, `puede_tener_stake_motor`, **ancla** y `pp_para_pick_llm`.

**Regla del ancla (2026-12-06, "que las estadísticas cuenten").** Familia calibrada
(ACREDITADA/LIMITADA): la p con la que decide la política, ya acercada al mercado (antes se
mostraba la p cruda del modelo y un más de 2,5 a 1,85 aparentaba +8,6 % cuando el motor
calculaba +0,3 %). Familia sin calibrar: el precio sin margen (par de dos vías; si no hay
apuesta contraria, la cuota menos el mayor margen de dos vías del partido) movido hacia los
datos de API-Football con peso 50 % × min(1, n/20), cero si n < 10, y empuje máximo ±6 pp;
la fuente lleva el sufijo `+DATOS` cuando los datos pesan. Antes el ancla era el precio puro,
así que las estadísticas no contaban y todo salía NO BET por construcción. Con muestra corta
(ligas pequeñas, pocos partidos con estadísticas detalladas) el ancla vuelve sola al precio:
el sistema se ajusta a lo que haya sin inventar ventaja. El encargo de cierre incrusta
esas cifras para los candidatos. `check-cierre-decision --cierre-json` calcula
p = ancla + Σ pp (cada factor ±5, total ±10), exige EV ≥ +3 %, al menos +2 pp de contexto
fuera de precio (`MIN_CONTEXT_PP_FOR_PICK_LLM`, motivo `PICK_LLM_SIN_CONTEXTO_PROPIO`) y, en props, que el
jugador sea TITULAR en el XI confirmado; lo registra en `llm_pivots` con `kind = PICK_LLM`
y guarda `p_anchor`, `anchor_source` y `context_pp`. Los props de jugador no tienen
apuesta contraria: su precio de partida es la cuota menos el mayor margen de los mercados
de dos vías del partido (`PRECIO_PROP_SIN_MARGEN_MAX_2VIAS`), movido por la estimación del
motor para el jugador con la misma regla de muestra (titularidades) y el mismo tope de ±6 pp. No hay PICK_LLM
con ancla < 20 % (cuota ~5 o más): sumar puntos a una probabilidad del 1 % no es una
lectura de entrenador. Por eso la tabla solo lista los props candidatos o con ancla ≥ 20 %. El encargo de preselección avisa de qué familias pueden recibir
stake del motor (las que tienen artefacto en `config/calibration/`).
**Contexto mínimo (revisión del lote 2026-12-06 22:00).** El empuje `+DATOS` podía dejar el ancla
ya con EV ≥ +3 % (River–Independiente: DNB Independiente @5.25 con mercado 17,7 % y ancla 23,7 %) y
un PICK_LLM pasaba sin un solo hecho de entrenador. En el ledger (4.910 selecciones liquidadas, 63
partidos) los empujes ≥ 3 pp empeoran el Brier frente al precio sin margen (0,170 → 0,174; con
empuje al tope 0,177 → 0,187) y las selecciones con EV ≥ +3 % solo por el ancla acertaron 16 de 90
(ROI −40 %). Por eso `pp_para_pick_llm` nunca baja de +2 pp y `pp_hasta_ev_minimo` guarda el hueco
del ancla sola (negativo si ya llega); la preselección ordena por ese hueco.

**Familias de resultado sin empuje (misma revisión, decisión del usuario).** En 1X2, DNB, doble
oportunidad, hándicap y las combinadas con resultado (`RESULT_FAMILIES` en `engine_numbers.py`)
el Brier del ancla empeora de forma monótona con el peso de los datos (1.701 liquidadas, 53
partidos: precio 0,1443, mitad de peso 0,1452, peso actual 0,1463; en 1X2/DC/DNB 0,2011 frente a
0,2043). La media de API-Football no ajusta por fuerza del rival ni sede, que es casi todo en el
resultado. Su ancla es el precio sin margen; goles, córners y tarjetas conservan el empuje (ahí no
empeora: 0,1877 frente a 0,1881 del precio). Las derivadas por minuto o mitad que dependen de quién
gana (descanso/final, margen, gana sin recibir, remontadas, resultado al minuto) siguen la regla por
extensión, sin backtest propio aún.
Se mide a unidad fija; el importe real lo decide el usuario. `ledger_cli.py pivots-report`
muestra por separado los PICK_LLM y los pivotes en papel. `PICK` y `PICK_TACTICO_PROP`
siguen sujetos a la monotonía.

**Tarjetas (2026-12-06).** Las líneas over/under de "Número de tarjetas" (partido y equipo, 90')
se valoran con la familia `CARDS` (`bet_engine/modeling/card_model.py`): amarillas + 2 × rojas de
API-Football, como liquida Bwin según `CARDS_COMMERCIAL_SETTLEMENT_POLICY`, sin descartar los
partidos con roja. Entran al modelo en la preselección y en el refresh, y salen en
`numeros_motor.json` con ancla del mercado sin margen, así que admiten PICK_LLM y papel. No
reciben stake del motor: la política añade `LIQUIDACION_COMERCIAL_NO_VERIFICADA` y no hay
calibración de la familia. Siguen sin modelo "Más tarjetas" (3 vías), "ambos equipos reciben
tarjeta" y las tarjetas de jugador.

**Remates y faltas de equipo (2026-12-06).** Bwin solo los ofrece en competiciones grandes
(Premier, LaLiga, Champions, Mundial...); en ligas menores o de Sudamérica casi no hay. Los
"N+ tiros" / "N+ faltas" de equipo y de partido (y sus over/under) reciben clave canónica
(`home_over_17_5_shots` = "18+ tiros" del local) y se valoran con las familias `SHOTS` y
`FOULS` del modelo, sin contrato verificado (Opta frente a API-Football sin reconciliar): como
las tarjetas, salen en `numeros_motor.json` y admiten PICK_LLM y papel, sin stake del motor.
Los tiros a portería ya tenían contrato verificado. Cuando el partido no trae estos mercados,
simplemente no aparecen: nada del flujo depende de que existan.

**Estadísticas por partido de la temporada anterior (2026-12-06).** Con la temporada avanzada,
los 20 partidos más recientes de un equipo grande son todos de esta campaña (liga + copas) y la
misma liga no llenaba el cupo de estadísticas detalladas: remates, faltas, córners y tarjetas se
modelaban con 8–12 partidos. `preselect_matches.py` completa ahora el cupo (`--detail-limit`, 20)
con partidos de la MISMA liga de la temporada anterior: una consulta `/fixtures` extra por
equipo y temporada (si no se pidió ya) y los detalles van en los mismos lotes de 20. Solo en
ligas con `statistics_fixtures` disponible y nunca en copas (ahí sigue el complemento de liga
doméstica). Esos partidos entran solo en `statistical_observations`, no en el histórico básico:
son más antiguos que los 20 recientes, así que la muestra de goles del modelo no cambia.
`detail_selection` lo registra (`policy = SAME_LEAGUE_WITH_PRIOR_SEASON_SUPPLEMENT`,
`prior_season_supplement_n`). El estimador ya marca la mezcla de temporadas
(`COMPETITION_MIX_FALLBACK`) y reduce un 15 % la confianza. Afecta a las preselecciones nuevas;
las existentes se reutilizan tal cual.

Filtro de régimen (decisión del usuario, 2026-12-06: "no es obtener data por obtener"). El
complemento solo entra si el equipo sigue siendo el mismo, según las alineaciones de API-Football:
- mismo entrenador: solo partidos del año pasado dirigidos por el entrenador de la alineación más
  reciente de esta temporada;
- misma plantilla: de los 11 titulares habituales de hoy (más titularidades en los últimos 10
  partidos con alineación), al menos el 60 % fue titular en >= 30 % de esos partidos del año pasado.
Si no se cumple, o no se puede verificar (sin alineaciones), no entra ninguno y el equipo se
queda con su temporada actual. `detail_selection.<lado>.prior_season_filter` registra la decisión
(`ACEPTADO_MISMO_REGIMEN`, `DESCARTADO_CAMBIO_DE_ENTRENADOR`, `DESCARTADO_PLANTILLA_RENOVADA`,
`DESCARTADO_CONTINUIDAD_NO_VERIFICABLE`, `DESCARTADO_ENTRENADOR_ACTUAL_DESCONOCIDO`), el entrenador y
la continuidad. Pendiente y aparte: descontar en el modelo base los partidos de ESTA temporada
anteriores a un cambio de entrenador (exige recalibrar goles) y un detector explícito de tendencia. El modelo vive fuera de `distributions.py` y
`observation_store.py` porque esos archivos están fijados por hash en la calibración de goles
y en los manifiestos congelados: editarlos invalida la única calibración del motor.

**Fuerza del rival (2026-12-06).** Una media cruda mezcla contextos: 20 remates contra el
colista no valen lo mismo que 13 contra un buen equipo. `preselect_matches.py` guarda en cada
partido `opponent_strength`: la clasificación de API-Football de TODA la liga (goles a favor y en
contra y puntos por partido), sin coste extra porque ya se pedía. `bet_engine/modeling/opponent_strength.py`:
- **Modelo:** remates, tiros a puerta y córners se estiman con cada partido del historial llevado
  a "rival medio" (lo producido / permisividad defensiva del rival^0,5; lo concedido / fuerza
  ofensiva del rival^0,5; fuerza contraída hacia la media con 6 partidos ficticios, límites
  0,6–1,7). El rival de hoy entra por su propia tasa concedida, también normalizada. Aviso
  `OPPONENT_STRENGTH_ADJUSTED_<n>` en la familia. Goles no se tocan (calibración fijada); faltas y
  tarjetas tampoco (su relación con la fuerza del rival no es monótona). Sin tabla, nada cambia.
- **Ficha del partido:** sección "Forma ajustada por rival": últimos 6 frente a la temporada, en
  crudo y ajustado, con la lectura MEJORA/EMPEORA/ESTABLE (±15 % en remates y tiros a puerta,
  ±30 % en goles) y si el calendario reciente fue de rivales flojos, normales o fuertes.
Limitación: es la clasificación actual, no la del día de cada partido (válido para prepartido,
no para backtests), y solo ajusta partidos de la temporada de la tabla.

**XI manual** (cuando API-Football aún no tiene el XI y SofaScore/Flashscore sí, ~T−45):

**Desde la consola (2027-01-01):** `xi-read` lee la captura o el texto y devuelve los 11 y 11 sin guardar nada;
`xi-confirm --file CONFIRMACION.json` guarda el once revisado (`xi_manual.json` con `confirmed_by_user`) y devuelve en
`data.siguiente` el refresh que hay que lanzar. Un once confirmado manda sobre volver a leer las capturas; en un refresh
`auto` posterior, si API-Football ya publica los dos onces completos, manda la API. Contrato:
`docs/PROMPT_FRONT_2027-01-01_subir_alineacion.md`. A mano, sin consola:

1. `hour-batch-research` y `hour-batch-schedule` crean `events/<FIXTURE_ID>/xi/` (con un
   LEEME) para cada prefinalista e imprimen la ruta. También avisan si algún `watch_players` es
   un rol genérico («Portero titular de X») en vez de un jugador: el refresh no puede comprobarlo.
2. Cuando salga el XI, el usuario suelta ahí las capturas (png/jpg) o pega el texto de la
   alineación en `xi/pegado.txt`. Sirven también capturas de suplentes: todo lo que va después
   de «Sustituciones/Suplentes/Banquillo» se descarta.
3. Lanza el refresh de ese partido con `--lineup-mode xi-confirmado --fixture-id <FID>` (sin
   `--manual-lineups-json`). Si hay capturas en `xi/`, el refresh llama a `tools/xi_manual.py`:
   OCR local con Vision de macOS (`tools/ocr_vision.swift`, compilado una vez en
   `outputs/.cache/ocr_vision`), solo acepta nombres que casan con la plantilla vista en la ficha
   (`squad`) o con los props del lote, lee las dos formaciones y exige 11 + 11 exactos. Si cuadra,
   escribe `xi_manual.txt` y `xi_manual.json` y sigue como `LINEUPS_EXTERNAL_CONFIRMED`, con
   formación. Si no cuadra, se detiene con `XI_MANUAL_NO_CUADRA`, lista lo encontrado y el texto
   no reconocido (¿debutante?) y deja `xi_manual_borrador.txt`: corrígelo, guárdalo como
   `xi_manual.txt` y repite. Un `xi_manual.txt` existente manda; `tools/xi_manual.py --rehacer`
   vuelve a leer las capturas.

Para mercados colectivos no hace falta: basta el refresh `sin-xi` antes de T−30 y pegar la
captura en el chat del cierre para que compruebe la condición de alineación.

**Posibles sanciones.** La API de bajas no siempre recoge sanciones (Braga–Arouca 2026-12-05:
Travassos, expulsado el 30-11). La ficha marca `<LADO>_POSIBLE_SANCION` cuando un jugador del
equipo vio roja en su último partido o en el último de la misma competición y no figura en la API
de bajas. Si la roja fue en otra competición la marca es `<LADO>_ROJA_EN_OTRA_COMPETICION` y no cuenta como
sanción (2027-01-01: de 38 jugadores en ese caso, 24 jugaron; en la misma competición, 4 de 86).

**Desde cuándo falta cada baja (2027-01-01).** Cada baja lleva `recency`: `NUEVA` (jugó el partido anterior),
`DESDE_EL_PARTIDO_ANTERIOR` (1 sin jugar), `ANTIGUA` (2 o más), `NO_HA_JUGADO_EN_LA_MUESTRA` o `SIN_CONFIRMAR`
(faltan datos de jugadores), con la fecha y los minutos de su último partido oficial. Las `DUDA` salen en línea y
señal propias (`<LADO>_HABITUALES_EN_DUDA`), no como bajas. `SIN_DATOS_DE_BAJAS` avisa de que la API no informa de
nadie; `regulars_not_playing` lista los habituales que no jugaron el último partido y nadie da de baja. Un partido
empezado y abandonado sale como `<LADO>_PARTIDO_SIN_TERMINAR` y cuenta para el descanso, nunca en las medias.

**Bajas en la ficha.** Cada baja lleva su certeza: `CASI_SEGURA` (sanción o cesión),
`PROBABLE` (lesión `Missing Fixture`) o `DUDA` (`Questionable`). Por cada baja habitual, la ficha
compara al equipo con y sin él de titular (goles, xG, tiros, córners) y los props de sus
compañeros con y sin él (media por partido, solo titularidades; hasta 12 líneas en el `.md`, todas
en el `.json`). Con menos de 3 partidos sin él marca `MUESTRA_INSUFICIENTE`. `prepare` le pasa
los props del lote; al regenerar con `tools/ficha_partido.py`, añade `--packet <paquete>`. El
analista debe decir quién hereda el puesto y, si la tesis depende de él, pedir el XI.

La ficha marca `SEDE_HOY_RARA` cuando la sede que da API-Football no es la habitual del local
(Zúrich–Lugano en Cornaredo, 2026-12-05). Casa/fuera se calcula por lado, no por ciudad.

#### Ficha profunda del partido y liquidación automática (2026-12-04)

Para cada fixture `REVISABLE`, `hour-batch-prepare` genera además
`events/<FID>/ficha_partido.md` y `ficha_partido.json`
(`bet_engine/context/match_dossier.py`). Usa el recolector de `prematch_phase1.py`:
20 partidos por equipo con eventos, alineaciones, estadísticas y jugadores
embebidos en `fixtures?ids=`, más clasificación, bajas del partido y cruces
directos. Son unas 9 llamadas a API-Football por partido sin caché.

- Por partido del historial: rival y su puesto actual, sede y altitud,
  entrenador y sistemas de ambos, marcador al descanso y al 60', minuto de cada
  gol y roja, xG, tiros, posesión, córners y etiquetas de guion.
- Agregados por ventana (5/10/20), misma sede que hoy, solo liga, solo
  entrenador actual, fuerza del rival y rivales de perfil parecido al de hoy.
  También qué hace cada equipo tras marcar o encajar primero, goles por tramo,
  descanso y congestión, y bajas cruzadas con los habituales.
- Señales de contexto: altitud, cambio de entrenador, descanso corto,
  congestión, bajas de habituales y cruces seguidos (posible eliminatoria).
- Suficiencia de datos: con `INSUFICIENTE`, el fixture pasa a
  `DATOS_INSUFICIENTES` y no admite prefinalistas. Si la ficha no se pudo
  recolectar (`NO_DISPONIBLE`), el fixture sigue `REVISABLE` con ese aviso.
- El lote se ordena por `analysis_interest`: suficiencia de la ficha, señales
  de contexto, margen bajo de la casa y opción ya autorizada por el motor. Es
  un orden de interés, no una probabilidad ni una autorización.
- El encargo exige una «lectura de entrenador» con referencias a la ficha,
  `evidence_refs` en cada candidato y un «Por qué no» con motivo futbolístico o
  de precio para cada fixture descartado.

Opciones: `--deep-api-calls N` (presupuesto API de la ficha; por defecto 12
por partido del lote, solo con `--confirm-external`; 0 = solo caché),
`--dossier-history N` (partidos por equipo, 20) y `--skip-settle-scores`. Si
la ficha de un partido sale `RECOLECCION_INCOMPLETA` (presupuesto o red),
regenérala sin repetir el lote:

```bash
.venv/bin/python tools/ficha_partido.py --eval-dir "$RUN" --fixture-id "$FID" --confirm-external \
  --output-dir "<paquete>/events/$FID"
```

Si Bwin retiró un evento («este evento no está disponible»: aplazado,
cancelado o sin oferta), el scraper lo detecta sin reintentar y el partido
queda `NO_DISPONIBLE_BWIN` (descartado); el resto del lote sigue válido.

Con `--confirm-external`, el prepare también pide los marcadores finales de
los partidos ya jugados con opciones del ledger sin liquidar (20 por llamada) y
liquida las filas paper. Sin esto el ledger no puede medir aciertos. A mano:
`tools/ledger_cli.py settle-paper --fetch-scores --confirm-external`.
Se pregunta desde 1 h 45 min después del inicio y solo se liquida lo que API-Football
da por terminado (`bet_engine/ledger/settlement_timing.py`).
El directorio `hour_batches/<fecha_hora>/packets/<id>/` guarda el inventario de
cada evento, el cruce comercial y el Markdown `encargo_analista_codex_argon.md`. El
ranking estadístico de fase 1 sigue disponible por separado.

Si el lote incluye capturas anteriores al cambio de navegación de Bwin, usa
`hour-batch-prepare --eval-dir "$RUN" --hour 14:00 --confirm-external --refresh-todo`.
Se recapturan las que carezcan de confirmación de **Todo** en el DOM y las
caducadas, siempre con el margen habitual. Los partidos que sigan sin
confirmación quedan marcados como cobertura limitada. El nuevo encargo pide
inventariar todas las familias de los catálogos y reservar la lista de
prefinalistas para opciones con un cruce verificable.

Para Gemini en web, añade `--export-gemini`. Abre `encargo_gemini.md` y
adjunta `mercados_gemini.json`. Este inventario contiene todas las selecciones
capturadas y la evidencia resumida del lote. Guarda el bloque JSON de
prefinalistas que devuelva Gemini en `prefinalistas_json`. En un agente con
acceso al proyecto basta `instruccion_analista_cuotas.txt`.

Para volver a capturar y preparar solo un partido, ejecuta primero
`odds-capture --eval-dir "$RUN" --fixture-id "$FID" --confirm-external` y
después `hour-batch-prepare --eval-dir "$RUN" --hour 14:00 --fixture-id "$FID"`.
El nuevo paquete contiene solo el objetivo. Usa su propio encargo y su propio
`prefinalistas.json`. El scraper abre la URL de evento con `market=-1` y
comprueba la categoría **Todo** en la interfaz cuando puede identificarla.
El diagnóstico distingue la categoría activa en el DOM de la vista solicitada
por URL. La captura vuelve a buscar «Ambos equipos recibirán X o
más tarjetas» en la categoría **Tarjetas** si falta en la extracción general.
El diagnóstico del scraper indica dónde se encontró o si quedó sin extraer.
Las tarjetas con liquidación pendiente pueden incluirse en prefinalistas como
exploratorias. Sus amarillas históricas se mantienen separadas de la
liquidación comercial y el cierre conserva `LIQUIDACION_PENDIENTE` para
contratos de este tipo.

El lote también cruza props de jugador con el detalle histórico de API-Football
que ya esté registrado en la corrida. Busca identidad inequívoca por nombre
normalizado en el histórico de los dos clubes y conserva el ID de API-Football.
Para tiros, tiros a puerta, faltas cometidas, asistencias, gol o asistencia y
amarillas como referencia de tarjetas, exige tres apariciones y 90 minutos con
la métrica observada en la misma liga y temporada. `player_prop_coverage`
indica qué quedó en el inventario y por qué. El lote y el export de Gemini
incluyen las muestras enlazadas con sus minutos, rol histórico y recuento para
la línea exacta. El agente analiza el encaje con el rival y deja una condición
de XI y rol. El cierre coteja jugador y equipo por ID con el XI disponible y
conserva el estado de liquidación. Crack bwin y las variantes de goleador se
conservan en el inventario. El cruce reutiliza la caché referenciada y no pide
detalle adicional a API-Football.

Los tiros a portería colectivos usan la política comercial
`bwin-opta-on-target-v1`. La liquidación Bwin se registra con proveedor
`OPTA_STATS_PERFORM` a partir de la confirmación aportada por el usuario. Un
umbral `N+` se representa como `over (N−0,5)`. Por ejemplo, `4+` corresponde al
contrato `over 3,5`. El histórico de estimación sigue procediendo de
API-Football. El catálogo conserva ambos proveedores y marca pendiente la
reconciliación empírica de sus conteos. Una eventual corrección estadística
posterior al corte no reescribe el expediente PREMATCH y solo entra en la
auditoría posterior.

Abre Codex o Argon en la raíz del repositorio con acceso de lectura
al RUN y permiso de escritura en la carpeta del lote. Pásale el contenido de
`instruccion_analista_cuotas.txt`, guardado junto a `encargo_analista_codex_argon.md`.
La misma instrucción queda al comienzo del encargo y en la última línea de
la salida del comando. El agente abre el
Markdown en disco, lee `lote.json` y consulta directamente los TXT de cuotas,
catálogos, cruces y fuentes estadísticas referenciadas. Deja el JSON en
`prefinalistas_json`, la ruta exacta que imprime el CLI. Puede escribir hasta
tres prefinalistas y un suplente, o una lista vacía. El encargo pide primero
la tesis favorable y sus condiciones, con el precio y la acreditación
probabilística por separado. Los datos sin calibración acreditada se usan
como diagnóstico exploratorio.

**Reglas de cupo de candidatos e investigación (2026-12-12):**
- Máximo **un candidato por partido** (prefinalista o suplente), `MAX_CANDIDATES_PER_FIXTURE = 1`. Si dos mercados del mismo partido compiten, se elige el mejor y el otro se explica en `case_for`. El validador rechaza `HOUR_SHORTLIST_MAX_1_PER_FIXTURE`.
- Cada candidato lleva `research_need`: `OBLIGATORIA` (la tesis depende de algo táctico o cualitativo que la ficha no responde), `OPCIONAL` (calibrada con una pregunta concreta de contexto; valor por defecto si falta) o `NO_NECESARIA` (calibrada y la ficha basta). Es solo una **etiqueta**: el research genera el encargo de todos los partidos, ordenados por necesidad, y la consola/encargo muestran la etiqueta para que el usuario decida a cuáles gastar el límite de Gemini Deep Research (NO_NECESARIA: la ficha y el motor bastan).
- Una búsqueda profunda por partido (el encargo ya se agrupa por evento). No hay cupo diario automático: el límite de Gemini lo gestiona el usuario con la etiqueta `research_need`.

### Investigación cualitativa dinámica por finalista

Después de recibir `prefinalistas.json`, la investigación externa es opcional.
Para generar un encargo breve de Gemini para un partido finalista ejecuta:

```bash
PREFINALISTAS="/ruta/completa/al/paquete/prefinalistas.json"

"$PY" prematch_steps.py hour-batch-research --eval-dir "$RUN" --hour 14:00 \
  --shortlist "$PREFINALISTAS" --fixture-id "$FID" --provider gemini --research-mode focused
```

La variable debe contener la ruta completa del archivo JSON. Si está vacía,
el shell la convierte en el directorio actual y el CLI lo rechaza con
`HOUR_SHORTLIST_FILE_REQUIRED`.

Para limitarla a un partido añade `--fixture-id "$FID"`. El comando crea por
evento:

- `events/<FID>/research/requests/encargo_gemini_<EID>_focused.md`
- `events/<FID>/research/requests/insumos_gemini_<EID>_focused.json`
- `events/<FID>/research/responses/gemini_<EID>_focused.md`

El prompt incorpora identidad, kickoff, mercado, cuota capturada, tesis,
condiciones de XI, contradicciones, política de liquidación y preguntas
específicas. Adjunta el prompt y el JSON en Gemini Deep Research. Copia su respuesta al
archivo de `responses`. Una reejecución actualiza el encargo y conserva la
respuesta existente. El único proveedor y modo activo es `gemini` con
`focused`, que ejecuta Gemini Deep Research de forma acotada (una pregunta por
candidato y hasta dos comprobaciones compartidas, preferentemente de los
últimos 14 días, con 4–6 fuentes primarias o medios locales y hasta 6
hallazgos). El CLI permite generar encargos antes del kickoff sin esperar a un
informe externo.

El lote prepara el receptáculo de respuesta para Gemini Deep Research (`focused`).
El cierre detecta su respuesta e ignora los receptáculos pendientes y archivos
vacíos. Los informes deben traer `fixture_id`, `event_id`, fecha de generación
y un corte prepartido compatible. `auditoria_informes.json` registra aceptación,
rechazo, SHA-256, fechas declaradas, contradicciones y fuentes repetidas.

Si no hay tiempo para Gemini, omite `hour-batch-research`. La ruta rápida
continúa con Python, Shadow y la revisión final local. La ausencia de Gemini
reduce cobertura cualitativa y no decide por sí sola `NO BET`.

La primera ejecución de Codex o Argon sobre `encargo_analista_codex_argon.md` ya debe
clasificar cada prefinalista mediante `requires_confirmed_xi`. No hace falta
una segunda ejecución intermedia para crear una lista temprana. Los futuros
`prefinalistas.json` sirven para ambas modalidades. Las listas antiguas sin
ese campo quedan pendientes de XI por defecto.

```bash
"$PY" prematch_steps.py hour-batch-refresh --eval-dir "$RUN" --hour 14:00 \
  --shortlist "$PREFINALISTAS" --lineup-mode xi-confirmado --confirm-external
```

Para cerrar un único finalista del paquete añade `--fixture-id "$FID"`. Se
puede repetir la opción para varios partidos. Los restantes no se incluyen en
ese `cierre.json` y conservan su estado para una ejecución posterior.

`PREFINALISTAS` es la ruta al JSON que escribió el agente. El refresco revisa
solo los fixtures de esa lista. `xi-confirmado` es la modalidad predeterminada.
Dentro de T−75 consulta los XI por fixture a
API-Football cuando falta una alineación completa. Un XI estructurado del
proveedor conserva su procedencia. Si ambos XI están completos, busca una
captura reciente posterior a la primera. La
comparación muestra el cambio de cuota del mismo contrato. Si desaparece la
selección original, lista las líneas vecinas como alternativas por revisar.
`--confirm-external` autoriza tanto la consulta API como una nueva captura Bwin
si hace falta. En `xi-confirmado`, la consulta de XI y Shadow admiten T−5;
una captura del mismo contrato posterior a la inicial y con hasta 20 minutos
de edad puede preceder al XI. Se verifica su identidad, hash y precio, y se
registra el orden temporal. Si falta o caduca, se intenta una nueva captura
hasta T−5. El proceso completo debe terminar antes de T−5 y del kickoff.
Al repetir el refresco se reutilizan los XI completos ya registrados y la
segunda captura si conserva su vigencia.

Si API-Football todavía no publica los XI y hay capturas de un proveedor
externo que muestran «alineaciones confirmadas», prepara un JSON estructurado
con 11 titulares por equipo, fixture y Event ID, URL, hora de recepción,
capturas y sus SHA-256. Para un solo fixture usa
`--manual-lineups-json outputs/matches/<EID>/lineups/manual/manual_lineup_<EID>.json`
junto a `--lineup-mode xi-confirmado --fixture-id <FID>`. El refresco valida
identidad, hora anterior al kickoff y hash de cada imagen, registra la fuente
como `LINEUPS_EXTERNAL_CONFIRMED` y evita consultar API-Football. La hora de
recepción no demuestra la hora de publicación del proveedor; los nombres sin
ID quedan como transcripción visual. Una captura Bwin reciente del mismo
contrato puede preceder a los XI, con vigencia máxima de 20 minutos.
La captura inicial del lote exige T−45. En `sin-xi`, la captura de cierre y
Shadow requieren T−30. En `xi-confirmado` el margen es T−5. Al agotarse el
margen se registra un cierre operativo. Una captura anterior sigue disponible
para análisis y auditoría, con precio pendiente de verificación.

Para revisar el mismo paquete sin esperar los XI, ejecuta:

```bash
"$PY" prematch_steps.py hour-batch-refresh --eval-dir "$RUN" --hour 14:00 \
  --shortlist "$PREFINALISTAS" --lineup-mode sin-xi --confirm-external
```

`sin-xi` permite cerrar mercados colectivos con `requires_confirmed_xi: false`
en el candidato. `lineup_condition` debe explicar por qué la tesis se sostiene
con los escenarios plausibles. Los props, los candidatos dependientes del XI y
las listas antiguas sin ese booleano quedan pendientes de XI. Shadow evalúa
solo los contratos habilitados para ese cierre y aplica sus controles de
calibración, muestra y precio. La segunda captura tiene que ser posterior a la
primera y también al XI si ya hay uno completo registrado en `sin-xi`. En
`xi-confirmado` puede preceder al XI si sigue vigente. Cada ejecución guarda
su modalidad en `cierre.json` y genera un encargo final independiente. Puedes
ejecutar `xi-confirmado` después con el mismo `PREFINALISTAS`.

Capa de jugadores del refresh (2026-12-09): en cada refresh, con XI o sin él,
los props de jugador se vuelven a casar con el catálogo de cierre y el código
actual (no se reutiliza la estimación del lote), con el historial de la
temporada completado con los partidos de liga (caché compartida, almacén
`outputs/.api_football_history_cache/player_fixtures/` y, con
`--confirm-external`, `fixtures?ids=`). Con XI confirmado se escribe
`<fixture>/duelos_banda.json` (lateral contra extremo) y el encargo trae la
tabla «Duelos de banda» y el perfil del árbitro. El resultado de la capa queda
en `player_layer` de `estado.json`; si falla, el cierre sigue sin ella.

Si el paquete contiene varios partidos y no sabes cuáles tienen ya los dos XI,
usa la modalidad automática:

```bash
"$PY" prematch_steps.py hour-batch-refresh --eval-dir "$RUN" --hour 22:00 \
  --shortlist "$PREFINALISTAS" --fixture-id 1492466 --fixture-id 1639807 \
  --lineup-mode auto --confirm-external
```

`auto` consulta cada fixture de forma independiente dentro de la ventana de XI.
Cuando acredita 11+11 aplica `xi-confirmado` y admite sus candidatos; cuando no,
aplica `sin-xi` y conserva únicamente candidatos colectivos con
`requires_confirmed_xi: false`. La terminal imprime `modo=xi-confirmado` o
`modo=sin-xi` para cada fixture y `estado.json` registra
`requested_lineup_mode` y `effective_lineup_mode`. Un XI ausente o un fallo
aislado de su consulta no bloquea los otros partidos del comando.

Cuando `sin-xi` devuelve `LISTO_REVISION_FINAL`, pasa al agente el contenido
de `instruccion_cierre_llm_<FID>.txt` del fixture concreto. El refresco indica
las siguientes rutas por partido:

- `refresh/<REFRESH_ID>/<FID>/revision_final_codex_argon.md`
- `refresh/<REFRESH_ID>/<FID>/instruccion_cierre_llm_<FID>.txt`
- `refresh/<REFRESH_ID>/<FID>/resultado_cierre_llm.md` (destino del informe que escribe el agente)

La instrucción limita al agente al Fixture ID y Event ID del directorio y
detecta solamente los informes cualitativos de ese evento. Así, un refresco
con varios partidos no mezcla Gemini, cuotas, XI ni decisiones. La ejecución
local realiza el razonamiento final `BET / NO BET` temprano. Cuando
`xi-confirmado` alcanza el mismo estado, el nuevo directorio de refresco crea
otro encargo individual para el cierre con alineaciones. Una decisión temprana
ya ejecutada no se duplica como apuesta nueva al repetir el cierre con XI. La
segunda ejecución sirve para candidatos pendientes o para auditar el cambio de
tesis y precio.

- **T−45** es el margen mínimo para iniciar una captura desde el lote.
- **T−30** es el margen del modelo para `sin-xi` y para `model` independiente.
  El cierre integrado `xi-confirmado` admite T−5. La segunda captura tiene
  una vigencia máxima de **20 minutos** para el cierre del lote.
- Si un XI o el precio siguen pendientes, consulta el estado impreso y repite
  el refresco mientras quede margen. Si el tiempo se agota, el cierre registra
  el bloqueo operativo por separado de la decisión del modelo.
- Si aparece un pendiente técnico, el encargo permite registrar la causa y
  revisar la tesis con la evidencia disponible. La falta de una captura,
  liquidación o modelo aplicable no constituye por sí sola un `NO BET`.

## 4. Entrega al analista final

En `LISTO_REVISION_FINAL`, usa `instruccion_cierre_llm_<FID>.txt`, anunciado como
`archivo_instruccion_cierre_llm` en la terminal, en
ese refresco **dentro de la carpeta del fixture**. El agente lee el paquete y
escribe `resultado_cierre_llm.md` en la ruta indicada. Los cierres antiguos
con `instruccion_agente_local.txt` siguen siendo compatibles en auditoría.
El agente formula su tesis y verifica el contrato, muestra y precio antes de
leer Shadow. Cada candidato indica si Shadow lo evaluó y, si no, el motivo.
Si un informe
cualitativo termina después de generar el refresco, repite el mismo comando
`hour-batch-refresh` para crear un encargo nuevo que lo detecte automáticamente;
no edites a mano el prompt anterior.

### Liquidación contra el marcador final (hallazgo 5, auditoría 2026-12-02)

Después del pitido final, liquida cada selección evaluada del fixture (BET o NO_BET)
contra el marcador real:

```bash
"$PY" prematch_steps.py hour-batch-settle --eval-dir "$RUN" --hour 14:00 \
  --fixture-id "$FID" --confirm-external
```

Hace una sola llamada a `fixtures?id=` (misma puerta `--confirm-external` que el
refresco de kickoff) y usa el marcador de 90' (`score.fulltime`, nunca `goals`: en
AET/PEN este último incluye la prórroga). Toma el último `cierre.json` de refresh
para ese fixture y escribe `liquidacion.json` de forma append-only (una segunda
llamada no reescribe nada ni repite la consulta). Solo liquida familias derivadas
de la grilla de goles (GOALS_FT/GOALS_TEAM, MATCH_RESULT_1X2, DOUBLE_CHANCE, BTTS,
DRAW_NO_BET, MULTIGOAL_TEAM, RESULT_AND_GOALS); el resto queda `NOT_SUPPORTED`
explícito — necesitan estadísticas completas del partido, no solo el marcador, y
liquidarlas sin esa base sería inventar el resultado. Cada selección se cruza con
`execution_ticket.allocations` (cuota de cierre ya refrescada, no la inicial, y la
decisión real: `decision`/`stake_pct_bank`/`p_model`/`ev_model`) y, si ya existe,
con el bloque de decisión de `resultado_cierre_llm.md` (hallazgo 10).

### Registro ampliado del ledger, Nivel B exploratorio y selector por defecto del motor (Pasos 2-7 de `docs/PLAN_CORRECCION_FLUJO.md`)

Desde la corrección de flujo de 2026-12-03, `hour-batch-prepare` y
`hour-batch-settle` registran en el ledger SQLite (`outputs/ledger/ledger.sqlite`)
no solo las selecciones que terminan apostadas, sino **todas** las opciones
`priced_and_linked_options` de cada lote, como filas "paper" (`source_stage =
"prepare"`) pensadas para recalibración futura, nunca para liquidación
automática. Cada fila lleva un `tier` (A = autorizada por el motor, B =
candidata exploratoria por bloqueo blando, C = bloqueada) y, si el lote trae
`football_context.standings`, un `plausibility_flag` (`CONTRADICE_TABLA` si el
lado que favorece `p_model_raw` está claramente peor en la tabla; nunca
bloquea nada, solo anota). Una fila ya liquidada por el cierre
(`source_stage = "cierre"`) nunca se pisa: el refresco de un lote posterior
solo puede completar columnas que sigan vacías. `hour-batch-settle` liquida
también estas filas "paper" (familias de la grilla de goles, mismo límite que
`liquidacion.json`: el resto queda sin liquidar, no se inventa el resultado).

El **Nivel B exploratorio** (`exploratorios_paper.json`, hasta 3 candidatos
por lote) es una lista de **solo registro**: identifica opciones con un
bloqueo *blando* (`CALIBRACION_NO_ACREDITADA` o `EV_CENTRAL_INSUFICIENTE`,
nunca un freno anti-fuga duro), cuota ≤4.20, EV≥0.05 y muestra bruta≥8. No
autoriza, no cambia `stake_pct` ni compite con el `execution_ticket`: solo
deja constancia en el ledger para medir después si estas candidatas
exploratorias habrían rendido.

El selector de `prefinalistas.json`/shortlist en `_read_shortlist` usa ahora
por defecto el shortlist automático del propio motor (`_build_auto_quant_shortlist`)
cuando el agente no entrega una lista propia o la entrega vacía. Si el
shortlist automático del motor también resulta vacío para ese lote (algo
frecuente en la práctica), se conserva el comportamiento histórico dirigido
por el LLM en vez de bloquear todo el lote; esto es una decisión de diseño
deliberada, no un defecto.

`tools/ledger_cli.py report` admite `--tier A|B|C`, `--since YYYY-MM-DD` y
`--only-settled`, y añade dos secciones al informe: `progreso_acreditacion`
(n liquidadas por familia/liga frente a los umbrales reales de
`calibration_accreditation.py`) y `llm` (ROI de "solo motor" frente a "motor +
veto LLM" cuando hay `llm_decision`, con `"INSUFICIENTE"` si n<30 por grupo).
Ver `docs/LEDGER_Y_CLV.md` para los comandos completos.

## 5. Márgenes efectivos, cierre y auditoría

Los márgenes son inclusivos en los límites positivos y el kickoff cierra todas las acciones operativas. `audit-event` sigue disponible. Los mínimos del listado son independientes de los de adquisición o modelado.

| Acción | Margen efectivo en minutos |
|---|---|
| Listado de primera elección | 45 por defecto |
| Listado de segunda y siguientes | 120 por defecto. `--min-lead` cambia el listado |
| Selección y recuperación local de ranking para el objetivo | Antes del kickoff |
| Bwin scan, histórico nuevo y captura de cuotas | 45 por defecto. `fixture-update` exige 45 para sus llamadas externas |
| Bwin bind y Bwin verify | 5 por defecto |
| Cierre del lote `sin-xi` | 30 |
| Cierre del lote `xi-confirmado` | 5 |
| Auditoría | Disponible también después del inicio |

`model --min-lead 5` es un argumento inválido. Un rechazo por tiempo registra causa, margen, kickoff y acciones aún disponibles en `outputs/matches/<EID>/operations/`, separado de `model/model_report_<EID>.json`. El resultado de una operación bloqueada carece de decisión del modelo. Los ensayos con `--asof` usan hora ISO con offset y se identifican como replay en los artefactos de decisión. Usa el reloj real para operar y para cualquier adquisición externa en `fixture-update` u `odds-capture`.

```bash
"$PY" prematch_steps.py audit-event --eval-dir "$RUN" --fixture-id "$FID"
"$PY" prematch_steps.py audit-event --eval-dir "$RUN" --fixture-id "$FID" \
  --asof 2026-11-22T00:02:00+01:00 --output-dir "$AUDIT_DIR"
```

El inventario por evento entrega archivos sueltos con rutas, SHA-256 en JSON, faltantes y alertas. En una auditoría, el corte queda acotado al kickoff. El inventario no reejecuta el modelo y se escribe como archivo nuevo. Para acreditar disponibilidad propia antes del inicio, ejecuta `audit-event` con reloj real cuando el análisis exista. La auditoría posterior coteja su huella con el registro. Los replays y las revisiones designadas como auditoría se marcan como reconstrucción o revisión retrospectiva. Un archivo preexistente sin registro verificable conserva esa incertidumbre.

### Recalibración de la λ de goles (modelo `CoherentMatchModeler_2.2_goal_rate_recal`, 2026-12-05)

El baseline 2.0_2.1A comprimía la tasa de goles por equipo hacia la media: infravaloraba al favorito que marca mucho y sobrevaloraba al débil que marca poco. Además infra-predecía el nivel medio en un ~5 %. En las predicciones OOS, la pendiente de goles reales sobre λ era 1,5 (lo correcto es 1). El monitor `sesgo_direccional.json` lo veía como sesgo hacia UNDER por encima de 0,02.

Desde esta versión, `distributions.py` aplica `λ' = 1,04·prior + 1,25·(λ − prior)`, con el prior de sede del estrato. Detalles:

- Se aplica solo a la métrica `goals`: GOALS_FT y todo lo que sale de su rejilla (1X2, ambos marcan, goles por equipo y hándicaps).
- GOALS_H1, córners y tarjetas no cambian.
- Los parámetros vienen de un ajuste sobre la primera mitad temporal. La evaluación se hace en la segunda mitad, con un corte estricto y 1.140 partidos de club.
- Resultados en test: el log-likelihood mejora (IC 95 % > 0) y la ECE de over 2,5 baja de 0,049 a 0,021.
- Reproducción con el lote de las 20:00 del 5-12:
  - el sesgo direccional baja de 0,024/0,026 a 0,015/0,015 en goles por equipo y totales;
  - deja de autorizarse «Barcelona menos de 1,5» a 3,9;
  - «Le Mans más de 1,5» queda en `REVISION_DIVERGENCIA_EXTREMA`.

Si se toca `distributions.py`, el hash cambia y GOALS_FT pasa a NO_ACREDITADA, porque falla cerrado. Después de cualquier cambio en el modelo, regenera la evidencia y el artefacto en este orden:

```bash
PYTHONPATH=. .venv/bin/python tools/evaluate_goal_rate_recalibration.py
PYTHONPATH=. .venv/bin/python tools/generate_calibration_artifact.py
```

Los manifiestos congelados de los experimentos (2B.2A y 2B3B) conservan el hash del baseline 2.1A. Su verificación de código detecta el cambio a propósito, así que el registro prospectivo 2B3B se omite sin bloquear el flujo. Con `GOAL_RATE_RECALIBRATION = {"stretch": 1.0, "level": 1.0}` se reproduce el baseline exacto.

## 6. Diagnóstico reproducido del 21–22 de noviembre de 2026

| Corrida o fixture | Evidencia local y corrección |
|---|---|
| `prueba_bwin_20261121_014321` | Ventana 21/11 15:00 a 22/11 03:00 Madrid. Es la primera corrida recuperada para el 21/11. |
| `prueba_noche_20261121_193430` | Ventana 21/11 19:34–23:59 Madrid. Es una corrida distinta. La ventana termina antes del kickoff de Miami. |
| `1647047` Atlético Mineiro–Boca Juniors | En ambos filtros guardados figura elegible. Ambos históricos apuntan a una versión anterior del filtro. El fixture falta en los dos históricos y rankings, aunque cada ranking coincide con su propio histórico. En la primera corrida consta un vínculo manual pendiente y en la segunda consta el evento observado sin vinculación verificada. Regenerar el listado era insuficiente. Primero verificar el vínculo, después adquirir el histórico y actualizar el ranking según el margen de cada operación. |
| `1649495` Inter Miami–Columbus Crew | El manifiesto de la primera corrida resuelve `cuotas_bwin_7912617_20261121T221211Z.txt`. El TXT dice 23:12:28 Madrid y su huella se comprobó. La copia canónica y el catálogo previo corresponden a la captura de la tarde. Pedir una ruta fija del scraper fue un error de la instrucción operativa. La dependencia de la ruta manual en `market-catalog` y el uso por el modelo de la copia canónica eran defectos del flujo. |
| Márgenes | La sugerencia `model --min-lead 5` era inválida en la práctica. El CLI ocultaba el suelo aplicando un máximo interno. Ahora lo valida al recibir los argumentos. |

## 7. Contrato para la consola local (`--json`, `day-run`, `batch-list`, `llm-export`, `llm-import`)

Capa añadida el 2026-12-07 (rama `feat/console-contract`, módulo `prematch_console.py`) para que una
interfaz local (`bet-console`) pueda orquestar el motor llamando a la CLI y leyendo JSON. El motor
sigue siendo la fuente de verdad; sin `--json` todos los comandos de siempre se comportan igual.

### `--json` en cualquier comando

`--json` puede ir en cualquier posición. El comando corre igual, pero los mensajes humanos van a
**stderr** (y al log de `outputs/logs`) y en **stdout** sale **un único objeto JSON**:

```json
{"schema_version": "1.0-console-contract", "command": "status", "ok": true, "exit_code": 0,
 "status": "COMPLETED", "reason": "NEXT:discover", "error": null, "hint": null,
 "counts": {...}, "paths": {...}, "next_action": {"command": "...", "hint": "..."},
 "fixtures": {"<fixture_id>": {"status": "...", "reason": "..."}}, "warnings": [...],
 "steps": [...], "data": {...}}
```

| Código | Significado | Ejemplos |
|---:|---|---|
| 0 | ok | etapa completada, listado escrito |
| 2 | **necesita acción manual** (`status = NEEDS_MANUAL`) | cola Bwin pendiente en `bwin-list`, competiciones en REVIEW o falta `--confirm-external` en `day-run`, respuesta del LLM que no valida en `llm-import` |
| 1 | error | artefacto ausente, argumentos inválidos, excepción |

- `data` trae el `steps/<paso>.json` del paso cuando existe (p. ej. `status` incluye
  `artifacts_present`, `next_suggested_command` y `manual_pending` con REVIEW y cola Bwin guardada).
- En `hour-batch-*` se parsea la salida: `fixtures` (estado por partido), `paths` (todas las líneas
  `  nombre[ FID]: /ruta`) y `warnings`.
- Sin `--json`, los errores controlados siguen devolviendo 2 como antes (compatibilidad).

### `day-run`: fase 1 idempotente con paradas manuales

```bash
"$PY" prematch_steps.py day-run --date 2026-12-07 --start 15:00 --end 03:00 --json
"$PY" prematch_steps.py day-run --date 2026-12-07 --start 15:00 --end 03:00 --confirm-external --json
```

Encadena `discover → filter → bwin-scan → bwin-list → stats-fetch → patterns` con las funciones
existentes y termina escribiendo `ranking_fase1.md`. Sin `--eval-dir` reutiliza la primera corrida de
fase 1 de esa fecha o crea una nueva `<ventana>_fase1_<stamp>` con `phase1_run.json` (así
`phase1-list --first-run` la encuentra). Cada etapa se **salta** si ya está hecha:

| Etapa | Se salta si | Red |
|---|---|---|
| discover | existe `fixtures.json` | sí |
| filter | `fixtures_major.json` es más reciente que `fixtures.json` y que el registro de competiciones | no |
| bwin-scan | existe `bwin_scan_reconciliation.json` (o no hay elegibles) | sí |
| stats-fetch | todos los verificados con margen ≥ 45' tienen histórico en `preselection.json` | sí |
| patterns | el ranking apunta al sha256 del `preselection.json` actual | no |

Se detiene con `NEEDS_MANUAL` (exit 2 con `--json`) e indica el comando para seguir cuando:

- una etapa con red es necesaria y falta `--confirm-external` (`CONFIRM_EXTERNAL_REQUIRED:<etapa>`);
- hay competiciones en REVIEW (`REVIEW_COMPETITIONS_PENDING:filter`, lista en `data.review_competitions`):
  clasifícalas con `registry-add` o sigue sin ellas con `--allow-review`;
- hay partidos sin vínculo Bwin verificado (`BWIN_QUEUE_PENDING:bwin-list`, lista en `data.bwin_queue`):
  `bwin-bind` + `bwin-verify --confirm-external`, o sigue sin ellos con `--allow-bwin-pending`.

### `batch-list`: lotes por hora y su estado (sin red)

```bash
"$PY" prematch_steps.py batch-list --eval-dir "$RUN" --json
```

Desde la jornada del 2026-12-24, una fila por lote fijo (12, 14, 16, 18, 20 y 22:00). Antes, una fila por hora `HH:00` de la ventana con partidos (o con carpeta `hour_batches/` ya creada), con la
**misma semántica de tramo que `--hour`** (dos horas; desde las 23:00 hasta el final de la ventana):
`fixtures`, `verified`, `starts_this_hour`, `first_kickoff_madrid`, `past` y `state`:
`SIN_PREPARAR` → `PREPARADO` (hay `lote.json`) → `RESEARCH` (hay encargos de investigación) →
`CIERRE` (hay `refresh/*/cierre.json`; `cierres_llm/cierres_total` cuenta respuestas guardadas).
Los tramos se solapan (16:00 incluye la hora de 17:00 igual que `--hour 16:00`).

### `picks-list`: picks del ledger por partido y tipo (solo lectura, 2026-12-08)

```bash
"$PY" prematch_steps.py picks-list --date 2026-12-08 --days 7 --json   # o --all-dates, --packet, --fixture-id
```

Junta `shortlist_candidates` (prefinalista, reserva, propuesta del motor), `llm_decisions` (decisión final)
y `llm_pivots` (pick LLM, respaldo, secundario, pivote, ajuste de contexto) en una lista por partido
(`bet_engine/ledger/picks_view.py`). Marca `vigente` lo del último cierre válido del partido (el respaldo
vigente es el último registrado) y traduce la liquidación a `estado` (PENDIENTE, GANADA, PERDIDA, NULA,
SIN_APUESTA, CANDIDATO...). La consola lo muestra en la pestaña **Picks** (`GET /picks`).

### `llm-export` / `llm-import`: el LLM sigue siendo manual

```bash
"$PY" prematch_steps.py llm-export --eval-dir "$RUN" --hour 21:00 --content | pbcopy          # preselección
"$PY" prematch_steps.py llm-export --eval-dir "$RUN" --hour 21:00 --fixture-id "$FID" --json  # cierre o research
"$PY" prematch_steps.py llm-import --eval-dir "$RUN" --hour 21:00 --fixture-id "$FID" --file respuesta.md --json
```

`--stage auto` (por defecto) elige: sin `--fixture-id` → `preseleccion` (`encargo_analista_codex_argon.md`
→ `prefinalistas.json`); con `--fixture-id` → `cierre` si hay refresh de ese partido
(`revision_final_codex_argon.md` → `resultado_cierre_llm.md`), si no `research`
(`research/requests/encargo_gemini_*.md` → `research/responses/`). Usa el paquete más reciente del lote
y el refresh más reciente (o `--refresh-id`).

`llm-import` copia la respuesta a la ruta esperada (sobrescribe la anterior sin dejar copias `.bak`,
decisión del usuario del 2026-12-09) y valida: en cierre ejecuta **`check-cierre-decision`** con el `cierre.json` del
refresh (y `--db` si se indica; registra PICK_LLM/AJUSTE_LLM/pivotes como siempre); en preselección
comprueba que es JSON con `candidates`. Si no valida → `NEEDS_MANUAL` + `INVALIDO_FORMATO` (exit 2).

**Informe de otro partido (decisión del usuario, 2026-12-23; `bet_engine/context/research_match_check.py`).** Gemini no
devuelve los IDs y `llm-import` antepone la cabecera del partido elegido, así que la validación de IDs no detecta un
informe pegado en el partido equivocado (PAOK – Larisa en Olympiakos – AEK). En `--stage research` se comparan las
menciones de cada equipo con las de los demás partidos de `fixtures_major.json`. Si no cuadran no se guarda: `NEEDS_MANUAL`,
`reason = INFORME_DE_OTRO_PARTIDO`, `data.aviso_partido` = `{esperado, parece (o null), parece_fixture_id,
menciones_esperado, menciones_parece}`. `--confirmar-partido` lo guarda igualmente y deja el aviso en `data`.

**Marca de analista (2026-12-14, `bet_engine/analytics/analyst_mark.py`).** Cada `prefinalistas.json` y cada
`resultado_cierre_llm.md` llevan quién los escribió: `gemini_carbon`, `deepseek_api` o `claude_code`.

| Canal | Cómo se marca | Origen grabado |
|---|---|---|
| Consola (`llm-import --analyst X`) | El selector de la pantalla manda sobre todo lo demás | `selector` |
| Respuesta que se firma (`"analista"` en la raíz del JSON o en el bloque JSON final del cierre) | `llm-import` sin `--analyst`, o `check-cierre-decision` | `declarado` |
| Claude Code escribe el archivo | Hook `PostToolUse` de `.claude/settings.json` → `tools/stamp_analyst.py --hook` (no toca una marca `selector`) | `entorno` |
| Nada de lo anterior | Queda `no_declarado`: aviso «laguna» en `llm-import` y `check-cierre-decision` | `no_declarado` |

La marca va en el archivo (raíz del JSON: `analista`, `analista_origen`, `analista_modelo?`,
`analista_marcado_utc`; en el Markdown, un comentario `<!-- analista: X · origen: Y -->` en la primera línea) y el
ledger la copia en `shortlist_candidates`, `llm_decisions` y `llm_pivots` (`analyst`, `analyst_origin`; el
shortlist del motor sale como `motor`).

```bash
"$PY" tools/ledger_cli.py analysts-report [--casa yosports] [--format json]   # quién acierta más, por etapa y tipo de pick
"$PY" tools/ledger_cli.py set-analyst --file RUTA --analista deepseek_api      # cerrar una laguna o corregir una marca
"$PY" tools/ledger_cli.py analyst-backfill                                     # copiar al ledger marcas de archivos antiguos
```

`analysts-report` da por analista: preselección (acierto de los prefinalistas frente a 1/cuota y ROI plano, con
el motor como referencia), cierres por decisión e inválidos, picks del cierre por tipo (RESPALDO, PICK_LLM, PIVOT,
PICK_SECUNDARIO: acierto, exigido, ROI, CLV) con el Brier del ancla frente al ajustado, y las **lagunas** (filas
sin analista con sus archivos). No nombra líder del respaldo hasta 30 liquidados en dos analistas.


## Calibración de más familias (2026-12-07)

El límite de calibración se mantiene (decisión del usuario): una familia solo recibe stake del motor
con un artefacto válido en `config/calibration/`. Se añadieron artefactos con el mismo protocolo
que GOALS_FT:

| Familia | Evidencia fuera de muestra | Nivel hoy | Por qué |
|---|---|---|---|
| GOALS_TEAM | 1.140 partidos, ECE 0,011, Brier 0,189 vs 0,196 (IC > 0) | NO_ACREDITADA | Bien calibrada, pero en el ledger Bwin acierta más (0,158 vs 0,164, 45 partidos): `SIN_VENTAJA_VS_MERCADO` |
| BTTS | 1.140 partidos, ECE 0,044, Brier 0,2429 vs 0,2447 (IC incluye 0) | **LIMITADA** | Pasa la regla y va por delante del mercado sin significación (59 partidos): stake máx. 0,75 %, mezcla 50 % con el mercado |
| CORNERS_TOTAL | 532 partidos de prueba (posteriores al ajuste de nivel), ECE 0,022, Brier 0,2137 vs 0,2212 (IC > 0) | **LIMITADA** | Pasa la regla y va por delante del mercado sin significación (42 partidos, medido con el modelo anterior) |
| CORNERS_TEAM | 532 partidos de prueba, ECE 0,015, Brier 0,2020 vs 0,2090 (IC > 0) | NO_ACREDITADA | En el ledger Bwin acierta más (0,241 vs 0,253, 32 partidos, modelo anterior al ajuste de sede): `SIN_VENTAJA_VS_MERCADO` |
| ON_TARGET_COLLECTIVE | 532 partidos de prueba, ECE 0,017, Brier 0,1985 vs 0,2073 (IC > 0) | **LIMITADA** | Sin contraste con el mercado todavía (0 partidos liquidados en el ledger) |
| SHOTS_COLLECTIVE | 531 partidos de prueba, ECE 0,030, Brier 0,1833 vs 0,1977 (IC > 0) | LIMITADA, **sin stake** | Liquidación Bwin `SETTLEMENT_UNVERIFIED`: la política bloquea (`LIQUIDACION_COMERCIAL_NO_VERIFICADA`); el artefacto solo mejora el ancla |
| CARDS_TOTAL | 1.050 partidos (walk-forward entero, sin factores), ECE 0,020, Brier 0,1972 vs 0,2053 (IC > 0) | LIMITADA, **sin stake** | Igual que remates: liquidación sin verificar. Contraste con el mercado: 4 partidos (< 30) |
| GOALS_H2 | 532 partidos de prueba, ECE 0,030, Brier 0,1871 vs 0,1914 | **LIMITADA** | Sin contraste con el mercado (mercado nuevo); el freno de periodo parcial sigue exigiendo n ≥ 14 y EV bajo ≥ +3 % |
| GOALS_TEAM_H2 | 532 partidos de prueba, ECE 0,026, Brier 0,1904 vs 0,1959 | **LIMITADA** | Igual que GOALS_H2 |
| BTTS_H2 | 532 partidos de prueba, ECE 0,023, Brier 0,1945 vs 0,1974 | **LIMITADA** | Igual que GOALS_H2 |

- `tools/generate_family_calibration.py` genera GOALS_TEAM y BTTS desde el corpus OOS de goles y
  las familias de conteo desde `tools/backtest_corners_calibration.py --metric corners|shots|on_target|cards`
  (walk-forward por el camino del motor en vivo: `enhance_match_model` con la fuerza del rival a la
  fecha, sobre caché de API-Football + `api_fixture_stats` + `preselection.json` enriquecidos).
  `oos_n` cuenta partidos, no líneas.
- Rutina: tras liquidar, `tools/backtest_corners_calibration.py --metric ...` (las cuatro) → `tools/generate_family_calibration.py`
  → `tools/update_market_benchmark.py`. Los artefactos caducan a los 90 días y se invalidan si cambia
  `distributions.py` (hash).
- Corpus de córners ampliado (2026-12-07, presupuesto aprobado por el usuario: ~1.000 llamadas):
  `tools/fetch_half_stats.py --league-season 71:2026 --league-season 72:2026 --league-season 103:2026
  --league-season 239:2026 --league-season 265:2026 --league-season 128:2026 --max-calls 1000
  --confirm-external` (Brasil A y B, Noruega, Colombia, Chile, Argentina). Una llamada `fixtures` por
  liga y luego `fixtures/statistics?half=true` por partido; el backtest suma 1.ª + 2.ª parte cuando la
  tabla marca los córners como coherentes. Más ligas: pedir presupuesto antes.
- **Nivel por sede y liga de los conteos (2026-12-07).** Medido por el camino del motor en vivo, el
  estimador encoge cada equipo hacia un prior común y reparte mal la sede: se quedaba corto en el
  local y largo en el visitante (córners 5,51/5,91 local y 4,91/4,52 visitante; remates local 14,3/16,0),
  lo que inflaba los "Menos de" y desordenaba los mercados por equipo, y además fallaba el nivel de
  algunas ligas (Brasil, Noruega). `tools/evaluate_count_level.py` ajusta en la primera mitad temporal
  (corte en la mediana, 2026-10-03) un factor local y otro visitante, y un ajuste por liga encogido
  hacia 1 (K = 50, ≥ 20 partidos), y lo comprueba en la segunda; solo escribe la métrica si el Brier
  de prueba mejora:

  | Métrica | Local | Visitante | Brier prueba | Escrito |
  |---|---|---|---|---|
  | Córners | ×1,106 | ×0,927 | 0,2078 → 0,2064 | sí (ligas 71/72/103/239) |
  | Remates | ×1,128 | ×0,969 | 0,1900 → 0,1833 | sí |
  | A puerta | ×1,093 | ×0,944 | 0,1997 → 0,1985 | sí |
  | Tarjetas | — | — | 0,179 → 0,182 (peor) | no: ya estaban bien (4,99 predichas vs 5,01 reales) |

  Los factores viven en `config/count_level.json`; los aplica `distributions.count_level_factors` en
  `build_model` (y `card_model` si algún día hay bloque de tarjetas) a λ y varianza. Sesgo residual en
  la mitad de prueba: córners ~3 pp a la baja en las líneas bajas (Más de 7,5: 0,743 vs 0,771);
  remates 4–5 pp a la baja en las líneas bajas (Más de 20,5/24,5: la media cuadra, la dispersión es
  demasiado ancha). Audita con contexto los "Menos de" bajos en esas dos familias. Los artefactos de
  métricas con factores usan solo la mitad de prueba. Al rehacerlo: backtest (las cuatro métricas) →
  `evaluate_count_level.py` → backtest → `generate_family_calibration.py` → `update_market_benchmark.py`
  (cambiar `distributions.py` invalida todos: regenerar también GOALS_FT con
  `tools/generate_calibration_artifact.py`).
- **Goles de la 2.ª parte y "1er equipo en marcar" (2026-12-07).** Antes no tenían modelo (total,
  por equipo, 1X2, doble oportunidad, ganador sin empate y ambos marcan de la 2.ª parte; "1er equipo
  en marcar" a 90', 1.ª y 2.ª). Se compararon en el walk-forward (532 partidos de prueba) tres formas de
  sacar λ de la 2.ª parte: λ(90') − λ(1.ª) (Brier O/U 0,1924, 1X2 0,6520), una familia directa sobre
  goles de 2.ª (0,1983 / 0,6541, peor que la tasa observada en O/U) y **λ(90') × fracción por sede**
  (0,1890 / 0,6429), que gana en todo: la resta sobrestimaba la 2.ª del visitante (0,76 vs 0,66 reales).
  `tools/evaluate_h2_goal_share.py` ajusta la fracción en la primera mitad temporal (local ×0,579,
  visitante ×0,515) y la escribe en `config/count_level.json` (`metrics.goals_h2`) solo si mejora a la
  resta; la lee `distributions.h2_goal_lambdas`. Contratos, modelo y liquidación en
  `bet_engine/markets/half_goal_markets.py`; claves `h2_*_goals`, `h2_home_win`… y `fts_{ft,h1,h2}_{home,none,away}`.
  "1er equipo en marcar": primer gol del periodo con probabilidad 1 − e^−(λl+λv), del local en
  proporción λl/(λl+λv); se liquida con la cronología de goles (minuto ≤ 45+ = 1.ª parte) y es familia
  de resultado (ancla = precio sin margen, sin empuje). Los derivados `gd_*`/`md_*` siguen con la resta.
  Sin modelo todavía: marcador exacto de 2.ª parte y "gana a cero / sin recibir goles | 2.ª parte".
  Rutina tras cambiar el modelo: `evaluate_h2_goal_share.py` → `generate_family_calibration.py`.
- **Arreglos de clasificación (2026-12-07).** Inventario de los 142 eventos capturados (mercados sin
  mapear o sin modelo por número de eventos) y lo que se hizo:

  | Mercado Bwin | Eventos | Ahora |
  |---|---|---|
  | <Equipo> va por delante en el marcador en cualquier momento | 113 | `LEADS_AT_ANY_TIME`, `lead_any_{home,away}_{yes,no}`: secuencia de goles por mitad (comprobado contra simulación); liquida con la cronología; familia de resultado |
  | Número de córners (0-13 / 0-15 o más), Par/Impar a 90' | 91 / 66 / 91 | `CORNERS_RANGE` / `CORNERS_ODD_EVEN` (`hs_c_range_ft_*`, `hs_c_odd_even_ft_*`), con la distribución de córners del motor |
  | <Equipo> - Número de córners (0-7 o más) | 65 | `CORNERS_RANGE_TEAM` (`hs_c_trange_{h,a}_*`) |
  | <Equipo> gana sin recibir goles / gana a cero \| 1ª o 2ª parte | 68 | `WIN_TO_NIL_HALF` (`gd_half_win_to_nil_{h1,h2}_{h,a}_{yes,no}`); familia de resultado |
  | <Equipo> mantiene la portería a cero | 42 | `CLEAN_SHEET` (`gd_clean_sheet_{h,a}_{yes,no}`) |

  Además la etiqueta `commercial_coverage` del catálogo (la que cuenta el inventario del brief de
  cierre) ya coincide con lo que valora el evaluador: 1X2, doble oportunidad, ambos marcan, ganador
  sin empate y goles por equipo de la 1.ª parte salían "no modelados" aunque tenían probabilidad, y el
  marcador exacto a 90' al revés (solo 0-0 y 1-1 se valoran; el resto se excluye por margen). Los
  derivados por mitades (`gd_*`, `md_*`) usan ya la λ de 2.ª parte validada (fracción por sede).
  Siguen fuera, a propósito: marcador exacto (margen alto), "Marcador exacto múltiple", empate de
  hándicap, "1.º córner" y córners/tarjetas por tramo de minutos (no hay cronología de córners ni
  tarjetas para liquidar ni medir) y los props de jugador (modo exploratorio). Las filas antiguas del
  ledger con estos mercados siguen como `UNMAPPED`; `tools/reclassify_goal_derived.py` las reabre.
- GOALS_H1 no se calibró: el contraste con el mercado ya es `SIN_VENTAJA` (60 partidos), así que
  quedaría NO_ACREDITADA igualmente.

## Props de jugador y pick secundario (2026-12-07)

| Pieza | Dónde | Qué hace |
|---|---|---|
| Goleador 1+/N+ y "Recibe una tarjeta" | `bwin_catalog.py`, `staking_and_policy.py` (priors por posición), `hour_batch_players.py` | Claves `player_player_scorer_{n}_plus_*` / `player_player_cards_1_plus_*`; tasa por 90' encogida al prior de su posición y binomial negativa, como remates y faltas. |
| Tablero de props | `engine_numbers.secondary_pick_board` → `numeros_motor.json["props_para_pick_secundario"]` | Hasta 3 por familia (cuota ≤ 15), ordenados por ventaja del motor sobre el precio sin margen; con últimas 5/3 y minutos de muestra. |
| Bloque de cierre | `cierre_decision_schema.py` | `"pick_secundario": [{"selection_id", "reason"}]`, máx. 2, junto a cualquier decisión. |
| Registro | `prematch_steps.py check-cierre-decision --cierre-json` | Desde 2026-12-09 cualquier selección del catálogo, con o sin número del motor; `llm_pivots` con `kind = PICK_SECUNDARIO`, sin stake. |
| Liquidación | `bet_engine/markets/player_settlement.py` vía `settle_any` / `settle-paper` | Goleador y tarjeta con eventos y alineaciones de la caché de API-Football (sin llamadas nuevas), por id de jugador; solo 90'; sin goles en propia ni penaltis fallados. Remates, a puerta, faltas (cometidas + recibidas) y asistencias con la estadística de jugador, solo si el partido terminó a 90'. Suplente = nulo; nombre que no casa o ambiguo = `NOT_SUPPORTED`. «Marca o asiste» (2026-12-21): gol por evento y asistencia por el campo `assist` del evento, cruzados con la estadística de jugador; discrepancia, o un «No» sin estadística (prórroga) = `NOT_SUPPORTED` (liquidación manual). |

El stake de props no cambia: `PROPS_EXPLORATORY_ONLY = True`. `tools/ledger_cli.py pivots-report` mide el pick secundario como los demás pivotes.

### Mercados raros rescatables (2026-12-09)

| Pieza | Dónde | Qué hace |
|---|---|---|
| Tablero del encargo | `bet_engine/context/rare_markets.py` → `mercados_raros.json` y sección "Mercados raros rescatables" del encargo de cierre | (a) Familias de nicho con número del motor (remates, tiros a puerta, faltas, fueras de juego, paradas, córners/tarjetas por mitad y hándicap, tramos, duelos de jugadores): la selección con más diferencia motor − precio por mercado. (b) Todo mercado del catálogo sin número, con su precio sin margen, si se liquida `AUTO` o `MANUAL` y los datos con que se razona. Hasta 60 mercados en el encargo; el resto en el JSON. |
| Liquidación automática nueva | `stats_settlement.settle_any`, `match_facts.team_stats_from_detail` | `SHOTS_COLLECTIVE`, `ON_TARGET_COLLECTIVE` y `FOULS_COLLECTIVE` de partido y equipo a 90' con "Total Shots", "Shots on Goal" y "Fouls" de API-Football (solo FT). |
| Liquidación manual | `tools/ledger_cli.py pivots-pending` / `settle-pivot --id N --result ganada\|perdida\|nula --nota "<fuente>"` | Para lo que API-Football no cubre (zona del remate, de cabeza, palo, penaltis, córners por tramos). Solo filas sin liquidar o `NOT_SUPPORTED`; guarda `settlement_source = MANUAL` y el CLV. |

En Betis–Como, con el código actual el catálogo baja de 184 a 98 mercados sin clasificar (duelos de
jugadores, "Equipo con más tiros a puerta", hándicaps de córners y tarjetas, asiáticos y tramos ya
tienen familia); los 98 restantes llegan al encargo por el tablero de mercados sin número.

### Calibración de props de jugador (2026-12-07)

La prueba con Sevilla–Málaga dio ventajas de +15 a +19 pp sobre Bwin. Causa principal: API-Football
escribe el cero como `0` o como `null` según el partido (nunca ambos en el mismo), y el motor trataba
`null` como dato ausente, así que la muestra solo conservaba los partidos con el suceso.
`hour_batch_players.stat_value` cuenta `null` como 0 dentro de un bloque presente.

`tools/evaluate_player_props.py` (sin red) predice cada titular de la caché con sus partidos anteriores
de la misma liga, temporada y equipo, ajusta en la primera mitad temporal y mide en la segunda
(corte 2026-10-28; 97.452 predicciones de prueba). Resultado en
`audit/iteracion_2_6_props/BACKTEST_PROPS.json`; parámetros en `config/player_props.json`.

| Familia | p media antes → ahora (real) | Log-loss antes → ahora | Encogimiento | Rival (k, β) | Escala |
|---|---|---|---|---|---|
| Remates | 39,4 % → 32,5 % (34,3 %) | 0,494 → 0,481 | 360 min | (5, 1,0) | 1,00 |
| A puerta | 23,7 % → 18,9 % (18,4 %) | 0,392 → 0,373 | 540 min | (10, 0,5) | 0,95 |
| Faltas (cometidas + recibidas, ver abajo) | 53,2 % → 54,3 % (51,5 %) | 0,557 → 0,552 | 360 min | (10, 0,5) | 1,00 |
| Goleador | 9,0 % → 6,3 % (6,1 %) | 0,201 → 0,181 | 900 min | (10, 0,5) | 0,95 |
| Tarjeta | 13,6 % → 15,5 % (15,7 %) | 0,455 → 0,427 | 1.350 min | (20, 1,0) | 1,10 |
| Asistencia | 8,5 % → 7,9 % (6,9 %) | 0,258 → 0,242 | 1.350 min | — | 0,95 |
| Marca o asiste | 21,5 % → 18,0 % (17,4 %) | 0,443 → 0,418 | 1.350 min | — | 0,95 |

El factor rival se calcula en `hour-batch-prepare` (`hour_batch_players.opponent_factor`, con las
observaciones de equipo de la preselección) y viaja en `player_evidence.opponent_factor`, así que el
refresh usa el mismo número. Tarjeta, asistencia y G+A tocan el techo de la rejilla (1.350 min): con
más datos podría convenir encoger más.

### Contrato de faltas de jugador en Bwin (2026-12-07)

"Jugador - Total de faltas (N+)" cuenta faltas **cometidas + recibidas**. Inferido sin red con 1.530
cuotas de 22 partidos terminados (capturas de `prospective_trial/captures` cruzadas con la caché de
API-Football, por id de jugador):

| Línea | Implícita Bwin | Cometidas | Recibidas | Cometidas + recibidas |
|---|---|---|---|---|
| 1+ | 79,5 % | 53,9 % | 55,7 % | 77,6 % |
| 2+ | 50,7 % | 23,4 % | 23,7 % | 51,7 % |
| 3+ | 26,3 % | 10,0 % | 7,9 % | 27,6 % |

**Corrección 2026-12-08 (reglamento de Bwin, confirmado por el usuario):** "Total de faltas" sin "a
favor" se liquida por la **regla 60**: solo cuentan las faltas **cometidas**, es decir, las
infracciones pitadas que dan tiro libre o penalti (con ventaja no cuenta, aunque luego haya
tarjeta). Las recibidas solo cuentan si el título dice "a favor" (**regla 61**). Bwin toma el dato
de StatsBomb. La tabla de arriba queda como registro de una inferencia equivocada: la implícita de
Bwin cuadraba con la suma, pero el reglamento manda. Por eso
`hour_batch_players.METRICS["PLAYER_FOULS_COMMITTED"]` y `player_settlement._STAT_FIELDS` cuentan ya
solo `fouls.committed`, y `config/player_props.json` se reajustó con ese contrato (fuera de muestra:
log-loss 0,4749 frente a 0,4977 antes del ajuste; previas por 90' D 1,00, M 1,22, F 1,19;
encogimiento de 540 minutos; factor rival k=10, β=1). El informe está en
`audit/iteracion_2_9_faltas_cometidas/informe.json`. Si la implícita de Bwin sigue cuadrando con la
suma, el motor verá ahora sistemáticamente que las faltas de jugador están caras (ventaja en «Menos»
o ninguna): es lo esperado, no un fallo.


## Pick de respaldo (2026-12-08)

Lo más probable tras el análisis, en cada partido y aunque la decisión sea `NO_BET`, para medir si el
análisis completo (ficha, research, motor, Pinnacle) elige mejor que la cuota. Sin stake.

| Pieza | Dónde | Qué hace |
|---|---|---|
| Reglas y tabla | `bet_engine/context/backup_pick.py` | Sin franja de cuota (2026-12-13), ancla >= 50 %, familia liquidable (props de un jugador desde el 2026-12-20 si son titular sólido con rol estable), contexto >= 0, sin Pinnacle (−3 pp) ni motor fiable (−10 pp) en contra. `board()` alimenta la tabla "Candidatos a pick de respaldo" del encargo de cierre. |
| Bloque de cierre | `cierre_decision_schema.py` | `"pick_respaldo": {"selection_id", "reason", "context_factors"?}` o `null`. |
| Control de motivos (2027-01-02) | `reason_check.py` | Contrasta el pick con la ficha del partido y con `"marcadores_probables"`. Solo avisa (`AVISO motivo …`); queda en `llm_pivots.reason_flags` y `pivots-report` lo mide. |
| Registro | `prematch_steps.py check-cierre-decision --cierre-json` (también `llm-import` de la consola) | Valida las reglas con `numeros_motor.json` y registra en `llm_pivots` (`kind = RESPALDO`, `refresh_id` `<refresh>#RESPALDO`, para poder coincidir con el candidato). Sin respaldo, solo avisa. |
| Liquidación | `settle-paper` (`llm_pivots.settle_pivots`) | Igual que los pivotes, con CLV. |
| Informe | `tools/ledger_cli.py pivots-report` (`llm_pivots.backup_report`) | Uno por partido (el último registrado). Acierto frente a 1/cuota y frente al ancla media, ROI, CLV y Brier ancla vs ajustada. Con >= 50 liquidados: `ACIERTA_MAS_QUE_LA_CUOTA`, `MEJOR_QUE_EL_PRECIO_SIN_MARGEN` o `NO_SUPERA_AL_PRECIO`. Habilitar stake lo decide el usuario. |

## Cuotas de referencia: Pinnacle vía The Odds API (plan gratuito, 2026-12-07)

**Para qué.** Solo se apuesta en Bwin, pero se puede **leer** el precio de Pinnacle y Betfair
Exchange, las casas más afinadas. Si Bwin paga más que la probabilidad justa de Pinnacle (sin
margen), es valor en Bwin. La cuota de cierre de Pinnacle es además la vara del CLV: dice si un
pick temprano tenía ventaja sin esperar cientos de resultados. Decisión del usuario: plan gratuito
hasta ver ganancia; pasar a pago (30 $/mes, 20.000 créditos e histórico) lo decide él.

**Puesta en marcha.** El usuario crea una cuenta gratuita en the-odds-api.com y pone la clave en
`config/.env` como `ODDS_API_KEY=...`. Luego, una vez:

```bash
.venv/bin/python tools/odds_api_cli.py sports --check-mapping
```

(gratis) valida que los `sport_key` de `config/odds_api.json` existen; corrige los que fallen.

**Coste y topes.** Cada llamada pide una liga con `h2h` (1X2) y `totals` (goles a 90') para
`pinnacle` y `betfair_ex_eu`: 2 créditos, y solo cobra si la liga tiene partidos. El plan gratuito
da 500/mes; los topes de `config/odds_api.json` son 450/mes y 15/día (≈ 7 ligas al día). Cada
llamada queda en la tabla `odds_api_calls` con lo que la API dice que queda; `budget` lo resume.
Props, córners y tarjetas no se piden (en The Odds API, los props de fútbol solo están en casas de
EE. UU.).

**Desde la consola (2026-12-08).** En «Lotes por hora», el paso 4 «Precio de referencia Pinnacle» pide
solo las ligas de los prefinalistas del lote, en la ventana de sus horarios
(`capture --fixture-ids …`; la etapa `early`/`mid`/`close` sale de lo que falta para el primero). Hazlo antes de
«Actualizar»: el refresh añade la justa de Pinnacle a `numeros_motor.json` y al encargo del cierre
(`referencia_externa`, solo 1X2 y goles a 90'). Repetirlo en las 2 h previas deja la captura de cierre para el CLV.
La pestaña «Cuotas de referencia» sigue para capturas por etapa de todo el día, `compare` y `value-report`.

**Rutina diaria.**
1. Temprano (T-48h a T-20h): Bwin con `tools/horizon_scan.py` para D+1 y, a la vez,
   `odds_api_cli.py plan --stage early` → `capture --stage early --confirm-external`.
2. Cierre (T-2h a T-0): `capture --stage close --confirm-external`, a la vez que el refresh del lote.
3. Sin red: `compare --min-ev 0.02` lista las cuotas de Bwin por encima del precio justo de
   referencia (capturas a ≤ 3 h de distancia) y su EV frente al cierre (`ev_vs_close`).
4. `value-report` mide, sobre resultados ya liquidados en `observations`, el acierto, el ROI plano
   y el CLV de "apostar en Bwin cuando paga más que Pinnacle". Con ≥ 50 liquidadas y ROI y CLV > 0
   marca `POSITIVO`; antes dice `SIN_DATOS`.
5. Si `capture` corrió antes de que phase1 trajera los partidos, `rematch` (sin red) los casa luego.

El casado con `fixtures` exige misma liga mapeada, kickoff a ± 3 h y los dos equipos (nombre
normalizado, token o prefijo común de 4 letras). Solo cubre ligas con mercado en The Odds API (las
grandes de Europa, copas europeas, MLS, Brasil…); las ligas menores del lote quedan sin referencia.
Las capturas en crudo se guardan en `outputs/odds_api/raw/<fecha>/`.

**Líneas asiáticas.** Pinnacle suele dar el total principal en línea asiática (3.0, 2.75, 3.75) y
Bwin en x.5. `reference_fair` ajusta una λ de Poisson a la cuota justa de esa línea (liquidando como
asiática: push devuelve; x.25/x.75 = medio stake en cada sublínea) y deriva las x.5 (`ref_method =
poisson`); si Pinnacle ofrece la x.5, se usa directa. Poisson no recoge la sobredispersión de goles:
trata el EV de esas filas con más cautela que el de 1X2. Betfair Exchange también devuelve `h2h_lay`
aunque no se pida; se guarda sin `canonical_key` y no se usa. Primera captura real (2026-12-07,
etapa early, Champions): 18 partidos, 2 créditos, Pinnacle con 1X2 y totales en los 18.

## Reglamento de fútbol de Bwin en la liquidación (2026-12-08)

El usuario compartió el reglamento de fútbol de Bwin. Correcciones aplicadas:

- **Goleador (YoSports, 2026-12-13)**: su reglamento (sección C, punto 14) exige titular en prepartido: el suplente que entra y marca **anula** (`SUBSTITUTE_SCORER_COUNTS = False` en `player_settlement.py`). Lo siguiente es la regla de Bwin, solo histórica.
- **Goleador (reglas 17c y 49 de Bwin)**: vale si el jugador sale al campo, aunque sea suplente; solo se anula si
  no juega. `player_settlement.player_summary` guarda `played` (jugadores con minutos) y `settle` liquida el
  goleador del suplente que entró. El resto de props de jugador se sigue anulando si no es titular.
- **Entradas (regla 56)**: interceptar un pase no es entrada. Motor y liquidación cuentan solo
  `tackles.total`; `config/player_props.json` reajustado (log-loss fuera de muestra 0,4484 frente a 0,4796;
  previas por 90' D 1,64, M 1,71, F 0,84). Informe: `audit/iteracion_2_10_entradas_solo_tackles/`.
- **Va por delante en cualquier momento (regla 30)**: los goles en propia meta no cuentan.
  `match_facts.goal_timeline` añade un 4.º campo (`True` si es propia meta) y
  `half_goal_markets.settle_lead` los salta; una línea antigua de 3 campos se lee como sin propia meta.
- **Faltas (reglas 60 y 61)**: solo cometidas, salvo mercados "a favor" (ver arriba).

Ya cuadraban: prórroga y penaltis fuera; tarjetas 1/2/3 con rango conservador; palo no es a puerta y el
bloqueado es remate; paradas de todos los porteros del equipo; propia meta no cuenta para goleador y sí
para el equipo. No medible con API-Football: córners concedidos y no sacados, tarjetas a quien no está en el
campo y la diferencia de proveedor (Opta/StatsBomb frente a API-Football).

## Cierre automático de cuotas (2026-12-23)

`tools/close_auto.py` corre cada 5 min con launchd (`~/Library/LaunchAgents/com.bet-tactical-engine.close-auto.plist`).
Si un partido con respaldo pendiente o apuesta registrada empieza en 2–12 min y aún no tiene captura de cierre en esa
ventana, lanza `hour-batch-close-capture` de ese partido; si no, termina sin usar internet. Un fallo se reintenta en la
siguiente pasada. Con el Mac dormido no corre. Estado: `outputs/logs/close_auto/estado.json`; log: `launchd.log` al lado.

- Ver qué capturaría ahora: `tools/close_auto.py --dry-run`
- Apagarlo: `launchctl bootout gui/$(id -u)/com.bet-tactical-engine.close-auto`
- Encenderlo: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.bet-tactical-engine.close-auto.plist`

La captura de cierre escribe también el CLV de la apuesta (`placed_bets.apply_close_odds`, solo con capturas a ≤ 30 min
del inicio) y `placed-bets --format json` añade `cierre_estado`: `EN_ESPERA`, `CAPTURADO`, `NO_CAPTURADO` o `RETIRADO`.

## Fija del día (2027-01-02)

Contrato completo: `docs/CONTRATO_2027-01-02_fija_del_dia.md`. Código: `bet_engine/ledger/daily_pick.py`.

- **Empieza el 2027-01-03** (`desde` en `config/fija_dia.json`). Con `"desde": null` estaría apagada: 1 u por pick principal.
- Para empezar, el usuario elige una jornada que aún no haya comenzado: `"desde": "AAAA-MM-DD"`. Desde ella solo la fija
  del día suma o resta; el resto va en papel y el freno cuenta desde 0. Una vez empezada, la fecha no se mueve.
- La fija se rehace con cada cierre importado y en la captura de cierre, y se bloquea `margen_minutos` antes del primer
  partido con pick guardado. Cada importación escribe una línea `FIJA_DEL_DIA … PROVISIONAL|CERRADA`.
- Nada la cambia después: `record_pivots` no modifica ni borra su fila. Un cierre posterior que la descarta solo deja la
  marca `descartada_despues`. Si no se guardó a tiempo, ese día no hay fija y no se reconstruye.
- `tools/ledger_cli.py fija-report`: día frente a lote y frente al azar. Revisar con 30 liquidadas de cada una.
