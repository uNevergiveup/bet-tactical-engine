# PLAN_PROGRESO_ANTICIPADO — progreso de `docs/PLAN_FLUJO_ANTICIPADO.md`

Rama: `refactor/etapa2-fundamentos` · hash de partida: `6f42c090` · inicio: 2026-12-04

## Comprensión

- Objetivo: poder correr el flujo `hour_batches` 1–2 días antes del partido, capturar cuotas de apertura, ver si hay candidatos de Nivel A y, si no hay, pasar al día siguiente; todo queda en el ledger para medir si apostar temprano rinde.
- Solo Bwin: nada de otras casas ni comparación entre casas; devig y referencia de mercado son los de Bwin.
- Todos los mercados capturados se clasifican (familia desconocida → clase por defecto `SIN_MODELO`), aparecen en el inventario y llegan al ledger; nada de listas cerradas nuevas. Explorar ≠ autorizar: una familia sin modelo calibrado no recibe stake.
- Props de jugador: se analizan sin XI oficial con un perfil de rol (`ESTABLE`/`ROTA`/`INESTABLE`/…); Bwin anula la selección si el jugador no es titular, así que `p_model_cond` NO se multiplica por `p_start_est` (este solo informa de `p_void_est`). Stake de props sigue en 0 (`PROPS_EXPLORATORY_ONLY = True`).
- Nada con red (scraper, API-Football, hour-batch reales, `--confirm-external`), no leo `config/.env`. Verificación con tests, datos existentes en `outputs/` en solo lectura y copias en `/tmp`. La ejecución real la hace el usuario con el runbook del Paso 6.
- Prioridad mínima si falta tiempo: Pasos 0, 1, 1B, 5 y 6.
- Sin tocar umbrales, `distributions.py`, `code_hashes` ni `PROPS_EXPLORATORY_ONLY`; migraciones solo aditivas; hooks nuevos en `try/except` que no abortan.

## PREEXISTENTE_SUCIO (al inicio)

- `M scraper_bwin.py`
- `M test/test_bwin_player_card_extraction.py`
- `?? prematch_scrape_report.py`
- `?? docs/PLAN_FLUJO_ANTICIPADO.md` (el plan, aportado por el usuario)

No se incluyen en mis commits.

## PASO 0 — Estado, línea base y verificaciones — ESTADO: COMPLETO

1. Rama `refactor/etapa2-fundamentos`, HEAD `6f42c090 feat: new logic`. Sucios: ver arriba.
2. `docs/PLAN_PROGRESO_FLUJO.md`: Pasos 0–10 del plan del 2026-12-03 **COMPLETO** (subpunto 5.3 OMITIDO).
   Ya existen y se reutilizan: `ingest_lote_observations` (`bet_engine/ledger/sync.py:310`), `settle-paper`,
   devig multivía, Nivel B exploratorio (`exploratorios_paper.json`), `plausibility_flag`.
3. **Línea base**: `tools/run_offline_tests.py` descubre **0 tests** (discover desde la raíz; `test/` no es
   paquete, ya documentado). Runner equivalente (mismo guard de `outputs/`, discover en `test/`, script en
   scratchpad `run_tests.py`): **1382 tests / 22 failures / 57 errors / 86 skipped** (79 fallos+errores,
   lista guardada para comparar en cada paso).
4. Este archivo.
5. Verificaciones:
   - **(a) Ventana.** `prematch_steps.py phase1-run --date YYYY-MM-DD [--window normal|--start HH:MM --end HH:MM]
     --confirm-external` (perfil `normal` = 15:00→03:00 del día siguiente; `discover_fixtures.build_window`
     cruza medianoche si `end <= start`). **Se puede pedir un día futuro**: ya existe la corrida
     `2026-12-04_1500_0300_fase1_20261203T202648382336Z` lanzada el 3-dic 20:26 UTC, y
     `hour-batch-prepare --eval-dir <RUN> --hour 18:00 --confirm-external` generó 3 paquetes del lote 18:00
     del 4-dic el 3-dic a las 21:34–22:17 UTC (~20 h antes; 5/5 partidos `REVISABLE`). `prepare` **no rechaza
     kickoffs lejanos**: solo hay mínimos (`ANALYSIS_MIN_LEAD_MINUTES`=30, `CAPTURE_MIN_LEAD`=45), ningún
     máximo; `evaluate_price_validity` solo exige captura < 180 min (`SCREEN_PRICE_AGE`). Un día entero
     (mañana incluida) requiere `--start 00:00 --end 23:59` (no probado en vivo → "verificar" en el runbook).
   - **(b) XI.** `prepare` **no usa ni exige XI**: props se evalúan con `lineup_confirmed=False` →
     `CANDIDATO_PROP_PENDIENTE_XI`. `refresh` tiene `--lineup-mode sin-xi|xi-confirmado|auto`
     (por defecto `xi-confirmado`, devuelve `XI_PENDIENTE` sin 22 confirmados). `football_context` en
     `lote.json` = `competition, season, referee, statistics_cutoff_utc, standings`. **No hay** lesiones,
     sanciones ni descanso en el contexto ni en `preselection.json` (búsqueda de injur/sanci/suspend/rest = 0).
     El descanso sí es derivable de `statistical_observations[side][].kickoff_utc` (últimos partidos).
   - **(c) Scraper.** Los topes son **fail-closed** (abortan con error), no truncan en silencio:
     `scroll_completo(max_pasos=900)` (`scraper_bwin.py:355`, lanza "Scroll incompleto");
     `expandir_mercados_masivo` 30 lotes de 25 clics (`:398`, lanza "Quedan acordeones cerrados");
     `expandMore` 18 rondas / 3 estancadas (`:131`, si quedan botones → `MOSTRAR_MAS_ATASCADO`);
     ciclo expansión+scroll 4 veces (`:851`, lanza "no convergen"); `EXTRACCION_INCOMPLETA` si quedan
     cerrados o "mostrar más". Timeouts de carga 60 s/45 s; `MAX_INTENTOS_SCRAPER=3`,
     `WAIT_BEFORE_EXTRACTION_MS=1500` (`config/constants.py`). Ninguno configurable por CLI salvo
     `--intentos`/`--sin-pestanas`. **Cortes reales de cobertura** (no topes): (1) solo se extrae la vista
     `Todo` (`market=-1`) + subpestañas de periodo dentro de cada acordeón; las categorías de Bwin
     (Jugadores, Tiros, Tarjetas…) **no se visitan**, salvo `Tarjetas` y solo para «Ambos equipos reciben X
     tarjetas» (en el lote del 4-dic: `PESTANA_TARJETAS_NO_IDENTIFICADA` en 2/2 revisados); (2) widgets de
     recomendaciones excluidos a propósito. `bwin_discovery.browser_collect_anchors(max_scrolls)` sí corta
     en `MAX_SCROLLS` (identidad de eventos, `--max-scrolls 20` en `phase1-run`), no afecta a mercados.
     Metadatos por evento: JSON de diagnóstico copiado junto a la captura (`prospective_trial/captures/<eid>/
     cuotas_bwin_<eid>_<stamp>.json`: `inicial`, `final`, `errores`, `vacios`, `no_disponibles`,
     `selecciones`, `recomendados_no_expandidos`, `ambos_equipos_tarjetas`, `vista_todo`) y
     `catalog.capture_coverage` (`declared_selection_rows`, `parsed_selection_rows`, `market_contexts`, `gaps`).
     → equivalente a `capture_stats`; se reutiliza. **Ningún mercado de tiros/tarjetas de equipo ni de faltas**
     apareció en los catálogos de los lotes del 3 y 4-dic (solo props de jugador: remates a puerta,
     asistencias, goleador); no se puede saber sin red si Bwin no los ofrecía o si están fuera de `Todo`.
   - **(d) `bwin_quotes`.** Sin columna de tiempo: el tiempo está en `bwin_snapshots.captured_at_utc`
     (enlace por `snapshot_sha256`). Copia `/tmp/ledger_prueba.sqlite`: 195 994 cuotas, 183 fixtures,
     229 snapshots (191 `prepare`, 38 `refresh`). Fixtures con 1 captura: 140; 2: 41; 3: 2 (**43 con ≥ 2**).
     Horas a kickoff de la primera captura: mín 0,8 · media 3,3 · máx 20,5; solo 5 fixtures > 12 h.
   - **(e) API-Football.** `prepare` no llama a API-Football (solo Bwin). Gasto en `phase1-run`
     (`preselection.json → api_usage.requests_sent`): 4 (2-dic, caché), 125 (3-dic), 96 (4-dic, 21 fixtures
     con identidad Bwin → ≈ 4,6/fixture + ~2 de descubrimiento). `refresh` usa `fixtures/lineups` y
     `fixtures?id=` (≈ 2/fixture); `settle` 1/fixture. `request_budget: 0` → **no hay límite diario en código
     ni config: DESCONOCIDO**.
   - **(f) Solo cuotas.** Existe: `prematch_steps.py odds-capture --eval-dir <RUN> --fixture-id <ID>
     --confirm-external` (solo Bwin, guarda captura inmutable nueva). Además `hour-batch-prepare
     --confirm-external` vuelve a capturar si la última captura tiene > 180 min, y no gasta API-Football.
   - **(g) Datos de jugador.** `events/*/` solo trae `catalogo.json` y `research/`. Por jugador, cada prop
     enlazado lleva `player_evidence.sample[]` con `kickoff_utc, minutes, position (G/D/M/F), role
     (STARTER/…), opponent, grid, team_formation, micro{...}, value` (7–8 partidos de su liga). **Solo
     contiene partidos en los que jugó**: no hay denominador de partidos del equipo (convocado sin jugar,
     lesionado), así que `starts_rate` es "titular sobre apariciones". Sin lesiones/sanciones.
   - **(h) Familias** (lotes 3-dic 17:00 + 19:00): 7 586 selecciones en catálogos, **1 438 en
     `lote.json`**. 34 familias; `UNMAPPED_COMMERCIAL_MARKET` = 2 972 (39 %, 191 encabezados distintos:
     doble oportunidad y goles, multigol por mitad, margen de victoria, par/impar, goleador por equipo…),
     `PLAYER_SCORER` 501, `COMBO_OR_HTFT` 753, `EXACT_SCORE*` 1 358, familias H2 (GOALS_H2, 1X2_H2,
     BTTS_H2…), `FIRST_TO_SCORE*`, `CORNERS_TOTAL_H1/H2`: **0 llegan a `lote.json`**. Ninguna opción
     autorizada. Con modelo (`BwinMarketEvaluator`): goles FT/equipo/H1, 1X2, DC, BTTS, DNB, handicaps,
     multigol, resultado y goles, córners FT; con devig: los mismos grupos (EH 1X2 sin devig);
     liquidación paper: solo la cuadrícula de goles (sección B). **Listas cerradas halladas**:
     1. `prematch_hour_batch.py:212` `non_actionable_families` (EXACT_SCORE*, COMBO_OR_HTFT) → `continue`.
     2. `:233` `target_scope not in {MATCH,HOME,AWAY}` → descarta props no enlazados y `UNKNOWN`.
     3. `:267` `if not (linked or option or card_review): continue` → **descarte silencioso** de todo lo
        que no tenga modelo/señal (UNMAPPED, H2, FIRST_TO_SCORE…). Es la fuga principal.
     4. `hour_batch_players.METRICS` (familias de prop enlazables) → `PERIOD_NOT_SUPPORTED` para
        `PLAYER_SCORER` (no se pierde del catálogo, pero no llega a `lote.json`).
     5. `COLLECTIVE_COUNT_METRICS` (mapa familia→métrica de señales; no filtra por sí solo).
     Lo crudo **sí** llega al ledger (`bwin_quotes` guarda todas las entradas del catálogo); lo que falta es
     la fila en `observations` y la visibilidad en `lote.json`.
   - **(i) Props.** `evaluate_player_prop_quant` (`staking_and_policy.py:227`), llamado desde
     `_market_options` con `lineup_confirmed=False` en `prepare` (→ `CANDIDATO_PROP_PENDIENTE_XI`, stake 0)
     y desde `_finalize_quant_tickets_and_boleta` en `refresh` con el rol del XI. Modelo: tasa por 90'
     del jugador (titular ≥ 45' si hay ≥ 4, si no apariciones ≥ 25'), *shrinkage* hacia un prior por
     posición, Binomial Negativa, minutos esperados `clamp(media titular, 65, 90)` (sí contempla salida
     antes del 90', no lesión), ventanas `last_3/last_5`. **Sin ajuste por rival** (no usa lo que concede
     el oponente ni ritmo). Exige titular confirmado al cierre; con `PROPS_EXPLORATORY_ONLY=True` añade
     bloqueo. No multiplica por probabilidad de titularidad. **Reglas de anulación**: el TXT/catálogo no
     trae texto de reglas (`settlement_rules_available=false` en todos los props). La política local
     `bwin-opta-player-props-v1` (en `catalogo.settlement_policies`) dice
     `participation_void_rule = VOID_ONLY_IF_PLAYER_DOES_NOT_ENTER_PITCH_ACTIVE_IF_STARTER_OR_USED_SUBSTITUTE`
     → **DISCREPANCIA con la regla del usuario** ("se anula si no es titular"): según el repo, un suplente
     que entra al 80' deja la apuesta viva. Pregunta pendiente; no cambio la regla.
6. Sin commit de código (el progreso no se commitea, regla A.3).

## PASO 1 — Auditoría de cobertura del scraper y metadatos de captura — ESTADO: COMPLETO (subpuntos 3–4 OMITIDOS con motivo)

Archivos: `tools/scrape_coverage_audit.py` (nuevo), `test/test_scrape_coverage_audit.py` (7 tests). Commit `7cd3ad27`.

- Solo lectura; con `--out` escribe `auditoria_cobertura.json/.md` donde se le indique (verificado: escrito en
  el scratchpad, `git status outputs/` sin cambios).
- **Resultado real, corrida del 3-dic (21 partidos, 6 lotes)**: 16 con `CAPTURA_CON_HUECOS(extraction_errors)`
  (1 además `scroll_bottom_not_reached`: Coquimbo–U. de Chile), 7 `COMPLETITUD_NO_CERTIFICADA` (ligas
  menores con 15–41 mercados: Jordania, Guatemala, Bahréin, Chipre, Paraguay; sin diagnóstico enlazado),
  1 `FAMILIA_AUSENTE` real (Aurora–Ind. Petrolero sin mercados de equipo ni H2 frente a Liverpool–Peñarol:
  posible captura corta, 40 vs 115 mercados), Roda–Volendam sin `PLAYER_SCORER` frente a Emmen–Utrecht.
  Los `extraction_errors` del 3-dic coinciden con lo que corrige el parche sin commitear del scraper
  (`5.7.17-column-header-picks-no-silent-discard`, PREEXISTENTE_SUCIO).
- **Corrida del 4-dic (5 partidos)**: 3 sin banderas (143–147 mercados, 902–1134 selecciones), Molde–Viking y
  Farul–FCSB con `extraction_errors`.
- Familias de equipo de tiros, tarjetas y faltas: **ausentes en las 15+5 competiciones** (solo `CORNERS_*` y
  props de jugador `PLAYER_ON_TARGET/ASSISTS/GOAL_OR_ASSIST/SCORER`). Ver (c) del Paso 0.
- Limitación: se agrupa por nombre de competición (`football_context.competition`); `lote.json` no trae
  `league_id`, así que "Premier League" (Bahréin) y otras homónimas se mezclarían.
- **Subpunto 3 OMITIDO**: el Paso 0(c) no halló topes que trunquen en silencio (todos abortan la captura), así
  que una bandera `--exhaustive` no añadiría mercados; además `scraper_bwin.py` está PREEXISTENTE_SUCIO.
  `capture_stats` ya existe de facto (diagnóstico JSON + `catalog.capture_coverage`) y la auditoría lo expone.
  El corte real es que solo se lee la vista `Todo` → pregunta pendiente (¿visitar categorías Jugadores/
  Tiros/Tarjetas detrás de una bandera? requiere prueba en vivo).
- **Subpunto 4 OMITIDO**: leer los contadores de pestañas requiere tocar el JS del scraper y probar en vivo;
  `declared_market_count` queda `null` y la auditoría lo anota.
- Tests: 7/7 OK (completo, truncado en tope, familia ausente en competición que la ofrece, sin tiros en
  competición que no los ofrece → sin bandera, pocos mercados/una selección/sin cuota, huecos, markdown).

## PASO 1B — Todos los mercados: inventario y fuera las listas cerradas — ESTADO: COMPLETO (subpunto 4 OMITIDO)

Archivos: `prematch_hour_batch.py` (+47 líneas: `UNMODELED_STATUS`, `_unmodeled_reason`, `_unmodeled_options`,
hook en `_prepare_event` con `try/except`, recuento en `_evidence_only_packet`), `bet_engine/ledger/sync.py`
(`ingest_lote_observations` recorre también `unmodeled_options`), `tools/market_family_inventory.py` (nuevo),
`test/test_all_markets_inventory.py` (5 tests). Commit `4dfdb181`.

- Lista cerrada 3 (`if not (linked or option or card_review): continue`) y 1–2 (`non_actionable_families`,
  `target_scope`): **se conserva la exclusión de stake** (las opciones no entran en `priced_and_linked_options`,
  así que shortlist, Nivel B, sesgo direccional y cierre no cambian) pero ya **no se pierden**: van a
  `fixtures[].unmodeled_options` con `quant_policy = {status: SIN_MODELO, bet_authorized: False,
  evaluation_lane: SIN_MODELO, blocking_reasons: [MERCADO_SIN_CLASIFICAR | FAMILIA_SIN_MODELO(x) |
  PERIODO_SIN_MODELO(H2) | PROP_NO_ENLAZADO_A_HISTORIAL]}` y llegan al ledger como **tier C**.
  `lote_evidencia.json` solo lleva `unmodeled_options_count` (no gasta contexto del analista).
  Familia no reconocida → la clase por defecto del repo (`UNMAPPED_COMMERCIAL_MARKET`, fila `SIN_CLASIFICAR`).
- Listas 4–5 (`hour_batch_players.METRICS`, `COLLECTIVE_COUNT_METRICS`): no filtran por sí solas; lo que no
  enlazan ahora cae en `unmodeled_options`. Sin cambios.
- Aclaración en código (`prematch_hour_batch.py`) y en el inventario: explorar no autoriza stake.
- **Inventario real** (paquetes ya existentes, por eso `sin_modelo = 0` y todo lo no modelado sale como
  `fuera_de_lote`):

  | Lote 3-dic | Familias | Capturadas | En lote | Con devig | Con modelo | Liquidables | Autorizadas | Fuera de lote | SIN_CLASIFICAR |
  |---|---|---|---|---|---|---|---|---|---|
  | 17:00 | 31 | 3 230 | 650 | 346 | 650 | 440 | 0 | **2 580** | 1 085 |
  | 19:00 | 34 | 4 356 | 788 | 434 | 788 | 510 | 0 | **3 568** | 1 887 |

  Familias con modelo: 16/17; con devig: 11/12; liquidables en paper: 8. Motivos de bloqueo más comunes:
  `COLA_EXTREMA_NO_ACCIONABLE`, `FUGA_PERIODO_PARCIAL_ALTA_VARIANZA`, `FUGA_1X2_MERCADO_EFICIENTE_SIN_MARGEN_CONSERVADOR`,
  `DIVERGENCIA_*`, `EV_CENTRAL_INSUFICIENTE`.
- **Simulación** sobre copia del lote 17:00 y `/tmp/ledger_prueba_1b.sqlite`: 2 580 `unmodeled_options` → la
  ingesta inserta 3 230 filas (650 `QUANT_CALIBRATED` + 2 580 `SIN_MODELO`), todas tier C, 0 autorizadas.
- **Subpunto 4 OMITIDO** (opcional): `api_fixture_stats` existe en el ledger, pero la liquidación de conteos de
  equipo (córners/tarjetas) requiere validar el mapeo de líneas y quién liquida (Opta vs API-Football); no
  cabe en ~80 líneas con garantías. Pregunta pendiente junto con la de props.
- Suite: 1394 / 22 / 57 / 86 → **sin regresiones** (mismos 79 fallos/errores).

## PASO 2 — Historial de cuotas y ciclo de vida de mercados — ESTADO: COMPLETO

Archivos: `bet_engine/ledger/lifecycle.py` (nuevo), `tools/ledger_cli.py` (`lifecycle-report`),
`bet_engine/ledger/store.py` (esquema 1.7: `observations.hours_to_kickoff_open REAL`, aditiva e idempotente,
protegida como columna de cierre), `bet_engine/ledger/sync.py` (`hours_between`, se rellena en
`ingest_lote_observations`), `test/test_ledger_lifecycle.py` (4 tests). Commit `8e6eec9d`.

- Corrección encontrada en la verificación: rellenar la columna en filas ya cerradas rompía la protección
  "no pisar" del cierre (`test_ledger_lote_observations`); se añadió a `_CIERRE_OWNED_COLUMNS`.
- **Resultado real** (`lifecycle-report --db /tmp/ledger_prueba.sqlite`): 43 fixtures con ≥ 2 capturas; todas
  las primeras capturas están a < 12 h del kickoff (tramos `6-12h` y `<6h`), así que **todavía no hay datos de
  >12 h** para comparar apertura temprana. Hallazgos:
  - Colectivos (GOALS_FT, 1X2, CORNERS_TOTAL): mediana de movimiento 0; p10/p90 ≈ ±4–7 % en `<6h`;
    desaparecen < 1 %.
  - **Props de jugador**: desaparece el 36–49 % de las selecciones (`PLAYER_SHOTS` 48,9 % en `6-12h`,
    `PLAYER_ON_TARGET` 35,8 % en `<6h`, `PLAYER_FOULS_COMMITTED` 36–46 %), mediana ≈ 0,3–0,5 h antes del
    kickoff (justo tras publicar el XI). Las cuotas de remates **suben** en ~70 % de los casos (mediana +4 %),
    las de faltas bajan en el 61 %. Para remates, entrar temprano no ha dado mejor precio en esta muestra.
  - `UNMAPPED_COMMERCIAL_MARKET`: 7–13 % desaparece.
- Suite: 1398 / 22 / 57 / 86 → sin regresiones.

## PASO 3 — Escáner por horizonte y recaptura — ESTADO: COMPLETO

Archivos: `tools/horizon_scan.py` (nuevo), `test/test_horizon_scan.py` (6 tests). Commit `b9b95adc`.

- Encadena comandos existentes: `phase1-run --date D --confirm-external` → `phase1-list --first-run --date D
  --show-run` (sin red) → `hour-batch-prepare --eval-dir RUN --hour H --date D --confirm-external` para
  H ∈ {15,17,19,21,23}:00 (rejilla de 2 h sin solapes; el de 23:00 cubre hasta las 03:00). `prepare` ya ingiere
  en el ledger, no hay paso de ingesta aparte. Lotes sin partidos → `NO_VERIFIED_FIXTURES_IN_HOUR`, se anota y
  sigue.
- Se detiene en el primer día con ≥ `--min-candidates` en `prefinalistas_quant_auto.json`, salvo `--all-days`.
  Presupuesto: comprueba `gastado + estimación_del_día ≤ --max-api-calls` antes de cada día; tras `phase1-run`
  usa el gasto real (`preselection.api_usage.requests_sent` + 2).
- Estimación PROVISIONAL: 2 + 5 × 25 fixtures = **127 llamadas/día**; con `--max-days 3` y el máximo por
  defecto (300) el plan marca `within_budget: false` y `--execute` haría 2 días y abortaría el 3.º.
- Recaptura: `odds-capture` existe (0(f)), `--plan-only` imprime la sugerencia a T-24 h, T-12 h y T-3 h.
- Verificado `--plan-only --start-date 2026-12-05` sobre el repo (sin red). Tests: para en el día 2 con
  candidatos, `--all-days` recorre 3, presupuesto excedido aborta, `--execute` exige `--confirm-external`.

## PASO 4 — Modo sin XI confirmado y riesgo de alineación — ESTADO: COMPLETO

Archivos: `bet_engine/markets/lineup_risk.py` (nuevo), `prematch_hour_batch.py` (hook en `_prepare_event`
con `try/except`: `lineup_status=PROBABLE`, `lineup_risk`; `_build_provisional_shortlist`;
`prefinalistas_provisionales.json` escrito con `try/except`), `test/test_provisional_lineup.py` (8 tests).
Commit `7d149408`.

- `prepare` no exige XI (0(b)), así que no se relaja nada: solo se añaden claves aditivas; `quant_policy`
  intacto (test de regresión con `deepcopy`).
- `lineup_risk`: descanso < 3 d → ALTO; < 4 d o ≥ 4 partidos en 14 d → MEDIO; sin descanso de ambos lados →
  DESCONOCIDO; sin datos de bajas → motivo `SIN_DATOS_DE_BAJAS_NI_SANCIONES` (nunca se inventa). Cortes
  PROVISIONAL. Usa partidos de cualquier competición (`statistical_observations` incluye copas y amistosos).
- Real (21 partidos del 4-dic, en memoria): 17 BAJO, 3 MEDIO (Farul–FCSB, Galatasaray–Rizespor,
  Alavés–Espanyol), 1 ALTO (Bayern–Paderborn: 2,99 d de descanso y 4 partidos en 14 d).
- `PROVISIONAL_STAKE_FACTOR = 0.5` (constante con nombre en `prematch_hour_batch.py`, fuera de
  `staking_and_policy.py`). Candidatos: Nivel A del motor de cualquier familia autorizada (sin lista
  cerrada); ALTO → `descartados`.
- Suite: 1412 / 22 / 57 / 86 → sin regresiones.

## PASO 4B — Props sin XI confirmado: perfil de rol — ESTADO: COMPLETO

Archivos: `bet_engine/markets/player_role.py` (nuevo), `prematch_hour_batch.py` (`_provisional_props`),
`test/test_player_role_props.py` (9 tests). Commit `2561e234`.

- `player_role_profile` sobre los últimos 8 partidos de `player_evidence.sample`: ESTABLE / ROTA /
  INESTABLE / NO_DISPONIBLE / DESCONOCIDO con cortes PROVISIONAL. Limitación: la muestra solo trae
  apariciones, así que `p_start_est` sobrestima la titularidad.
- `props_exploratorios`: ESTABLE y ROTA (`ROL_VARIABLE` + aviso de reevaluar a T-75); `en_vigilancia`:
  INESTABLE, DESCONOCIDO y NO_DISPONIBLE con motivo. `p_model_cond` = `p_model` del motor **sin
  multiplicar**; `p_void_est = 1 − p_start_est`; `stake_pct = 0`. El motor sí contempla salida antes del
  90' (minutos esperados entre 65 y 90), no lesión ni cambio táctico → limitación anotada.
- **Ajuste por rival**: el modelo no lo usa (0(i)) → no se construye; cada prop lleva `PROP_SIN_AJUSTE_RIVAL`.
- **Regla de anulación**: `void_rule = ANULA_SI_NO_TITULAR` (la del usuario). El catálogo no trae texto de
  reglas (`void_rule_text = null`, `void_rule_verified = false`). La política local
  `bwin-opta-player-props-v1` dice `VOID_ONLY_IF_PLAYER_DOES_NOT_ENTER_PITCH_ACTIVE_IF_STARTER_OR_USED_SUBSTITUTE`
  → `void_rule_discrepancy = true`. **No se cambió la regla**: pregunta pendiente.
- Real (lotes del 4-dic 18:00, en memoria): 130 props evaluados → 89 ESTABLE, 32 ROTA, 9 en vigilancia
  (6 INESTABLE, 3 DESCONOCIDO); solo 3 sin bloqueo del motor.
- `PROPS_EXPLORATORY_ONLY` sigue en `True` (test). Suite: 1421 / 22 / 57 / 86 → sin regresiones.

## PASO 5 — Informe de sensatez de los prefinalistas — ESTADO: COMPLETO

Archivos: `tools/prefinalist_sanity_report.py` (nuevo), `test/test_prefinalist_sanity_report.py` (6 tests).
Commit `93b06bb0`.

- Escribe solo `revision_prefinalistas.md/.json` (test: el resto de artefactos queda byte a byte igual).
  Para paquetes anteriores al Paso 4 calcula la lista provisional en memoria (`CALCULADA_EN_MEMORIA`).
  `MERCADO_VISTO_UNA_VEZ` consulta el ledger en modo `ro`.
- Cabeceras reales (salida en scratchpad, nada escrito en `outputs/`):
  - 3-dic 17:00 (`db4afcf6…`): 0 autorizadas · 0 AUTO_QUANT · bloqueos: COLA_EXTREMA_NO_ACCIONABLE 171,
    FUGA_PERIODO_PARCIAL_ALTA_VARIANZA 163, FUGA_1X2_MERCADO_EFICIENTE_SIN_MARGEN_CONSERVADOR 94,
    DIVERGENCIA_MODELO_MERCADO_NO_VERIFICABLE 74, EV_CENTRAL_INSUFICIENTE 67.
  - 3-dic 19:00 (`81eb0528…`): 0 autorizadas · 0 AUTO_QUANT · COLA_EXTREMA 194, FUGA_PERIODO_PARCIAL 181,
    DIVERGENCIA_NO_VERIFICABLE 108, CALIBRACION_NO_ACREDITADA 81.
  - 4-dic 18:00 (`1d9aac3f…`): 0 autorizadas · **2 AUTO_QUANT, ambos props** de remates a puerta 1+
    (Reijnders @ 1.58, EV +29 %; Laci @ 2.00, EV +27 %), ambos ESTABLE, banderas `EV_SOSPECHOSO,
    MUESTRA_CHICA, SIN_DEVIG, MERCADO_VISTO_UNA_VEZ, PROP_SIN_AJUSTE_RIVAL, PROP_ANULACION_NO_VERIFICADA`
    → con los criterios del runbook **no tienen sentido como apuesta**; quedan como observación.
- Suite: 1427 / 22 / 57 / 86 → sin regresiones.

## PASO 6 — Runbook — ESTADO: COMPLETO

Archivo: `docs/RUNBOOK_FLUJO_ANTICIPADO.md` (120 líneas). Commit `df5bb4a1`.
- Todos los comandos citados responden a `--help` sin red (`phase1-run`, `phase1-list`, `hour-batch-prepare`,
  `odds-capture`, `hour-batch-refresh`, `hour-batch-settle`, `check-cierre-decision`, `ledger_cli`
  `ingest-lote-observations`/`lifecycle-report`/`settle-paper`, `backup_ledger.py`, las 4 herramientas nuevas).
- Marcado "verificar": `phase1-run` con ventana distinta de `normal` (partidos antes de las 15:00).
- El smoke test B se adaptó: no hay `--exhaustive` (Paso 1.3 omitido con motivo).

## PASO 7 — Verificación final — ESTADO: COMPLETO

- Suite (`discover test/` con guardia offline): base 1382 OK / 22 FAIL / 57 ERROR / 86 SKIP → final
  1427 / 22 / 57 / 86. Mismos 79 fallos preexistentes, **sin regresiones**; +45 tests nuevos.
- Herramientas re-ejecutadas sobre la corrida del 3-dic y `/tmp/ledger_prueba.sqlite`:
  auditoría 21/21 partidos con banderas (14 `CAPTURA_CON_HUECOS(extraction_errors)`, 7
  `COMPLETITUD_NO_CERTIFICADA`); inventario 17:00 = 3230 opciones (650 con modelo, 2580 `SIN_MODELO`,
  0 fuera de lote), 19:00 = 4356 (788 / 3568 / 0); sensatez: 0 autorizadas / 0 AUTO_QUANT en ambos;
  lifecycle: 43 fixtures con ≥ 2 capturas.
- `git status --short`: solo PREEXISTENTE_SUCIO (`scraper_bwin.py`, `test/test_bwin_player_card_extraction.py`,
  `prematch_scrape_report.py`, `docs/PLAN_FLUJO_ANTICIPADO.md`) + este archivo (sin commitear por regla).
- Commits: 7cd3ad27, 4dfdb181, 8e6eec9d, b9b95adc, 7d149408, 2561e234, 93b06bb0, df5bb4a1.

## Respuestas del usuario (2026-12-04)
1. Anulación de props: **Bwin anula si el jugador no arranca de titular** (aunque entre luego). Si es titular y se lesiona/sale, la apuesta corre. La política del repo (`VOID_ONLY_IF_PLAYER_DOES_NOT_ENTER_PITCH…`) es incorrecta → pendiente corregir.
2. Factor 0,5 sin XI / riesgo MEDIO: pidió explicación.
3. Ajuste por rival: quiere que el motor haga el encaje jugador-rival (y con XI, estrategia del entrenador).
4. Liquidación de props/conteos: pidió explicación.
5. Categorías Bwin: solo "Todo"; no visitar otras pestañas.
6. Partidos < 15:00: pocos; no prioritario.

## Cambios tras las respuestas (2026-12-04)
- Anulación de props corregida en `bwin_catalog.py` (`VOID_IF_PLAYER_NOT_IN_STARTING_XI_…`), `player_role.py` e informe.
- Stake provisional por riesgo: BAJO/MEDIO 100 % `APOSTAR_YA`; DESCONOCIDO 50 %; ALTO 0 `ESPERAR_XI`.
- Suite 1429 / 22 / 57 / 86, mismos fallos que la base.
