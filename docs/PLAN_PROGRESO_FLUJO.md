# PROGRESO — PLAN_CORRECCION_FLUJO

Rama: `refactor/etapa2-fundamentos` (sin crear ramas, sin push). Fecha de inicio: 2026-12-03.

## PREEXISTENTE_SUCIO (al empezar, `git status --short`)

Prácticamente todo el árbol de trabajo tiene cambios sin commitear de sesiones previas (ver
lista completa en el `git status` de esta sesión). Resumen de los archivos relevantes para este
plan que ya estaban sucios antes de tocar nada:

`AGENTS.md`, `CLAUDE.md`, `bet_engine/acquisition/api_client.py`, `bet_engine/analytics/early_tactical_scout.py`,
`bet_engine/context/research_parser.py`, `bet_engine/ledger/store.py`, `bet_engine/orchestration/multi_orchestrator.py`,
`config/competition_registry.json`, varios `docs/*.md`, `instructions/analysis_instructions.txt`,
`motor_probabilistico.py`, `prematch_ai_packager.py`, `prematch_hour_batch.py`, `prematch_multi.py`,
`prematch_opportunity_scanner.py`, `prematch_phase1.py`, `prematch_prospective_trial.py`, `prematch_release.py`,
`prematch_runtime.py`, `prematch_steps.py`, `prematch_tactical_intelligence_v1050.py`, varios `test/test_*.py`,
`tools/ledger_cli.py`, `validate_prematch.py`. Archivos nuevos sin commitear: `bet_engine/ledger/cache_sync.py`,
`bet_engine/ledger/sync.py`, `docs/BASE_DE_DATOS_SQLITE.md`, `docs/PLAN_CORRECCION_FLUJO.md`,
`docs/PLAN_IMPLEMENTACION_PASO_A_PASO.md`, `docs/PLAN_PROGRESO.md`, `test/test_ledger_cache.py`.

**Discrepancia con la regla 10**: casi todos los archivos que este plan necesita tocar
(`bet_engine/ledger/store.py`, `bet_engine/ledger/sync.py`, `prematch_hour_batch.py`,
`prematch_steps.py`, `tools/ledger_cli.py`, `CLAUDE.md`, `AGENTS.md`, varios `test/test_*.py`)
ya estaban sucios (modificados o `??`) antes de empezar. Decisión final adoptada (más simple que
el intento de aislar con `git stash` anotado en una versión anterior de esta nota, que se
descarta: el riesgo de conflicto al hacer `pop` sobre archivos tan extensamente reescritos por
la sesión previa era alto): leo la regla 10 de forma literal. **Edito estos archivos in-place
cuando el paso lo exige** (la base de código que corren mis pruebas es la del árbol de trabajo
real, no la de un commit), **pero nunca los incluyo en `git add`/`git commit`**. Cada paso deja
constancia aquí de exactamente qué función/línea añadí o cambié en cada archivo sucio, para que
el usuario pueda revisarlo y commitearlo junto con el resto de su trabajo cuando decida. Los
commits de cada paso solo contienen: (a) archivos nuevos y limpios creados por mí (tests nuevos,
módulos nuevos con nombre propio, documentos nuevos) y (b) archivos que ya estaban limpios al
empezar esta sesión (ej. `bet_engine/markets/staking_and_policy.py`, `bet_engine/ledger/metrics.py`).

## PASO 0 — Línea base y verificaciones — ESTADO: COMPLETO

1. `git status --short` guardado arriba. `git log -5`: `e8e684a3 feat(ledger): registra
   probabilidad en sombra...` (HEAD), `ca8847d1`, `48565292`, `7d4fe2d3`, `e71ea21b`.
2. **Discrepancia con la regla 5**: la línea base declarada en el plan (1284/23/55/82) no
   corresponde al estado actual del árbol (que ya incluye trabajo posterior no commiteado de
   sesiones anteriores). Con el runner equivalente (discover en `test/`, mismo guard de
   `outputs/`, intérprete `.venv/bin/python` = Python 3.14.7, único disponible en el repo) el
   resultado **medido ahora, antes de tocar nada**, es:
   - **Tests 1317 / failures 22 / errors 57 / skipped 86.**
   Se adopta esta cifra como línea base real de esta sesión (regla 13: el hecho declarado no se
   cumple tal cual en el repo; se anota y se adapta). Lista de 79 fallos/errores guardada en
   `/private/tmp/claude-501/s/589602257668/scratchpad/baseline_fail.txt` para diff en cada paso.
   Comando usado (recreable): script temporal que llama a
   `unittest.defaultTestLoader.discover('test', pattern='test*.py', top_level_dir='test')` con el
   mismo `offline_test_guard.install([...])` que usa `tools/run_offline_tests.py`. El runner
   "oficial" (`tools/run_offline_tests.py`) sigue descubriendo 0 tests porque discover arranca en
   la raíz y `test/` no es paquete (confirma la nota ya conocida de `docs/PLAN_PROGRESO.md`).
3. Este archivo.
4. Verificaciones:
   - **(a) `league_id` en `fixtures`**: `_fixture_row_from_dict` (`bet_engine/ledger/sync.py:105`)
     lee `league_id` **solo** de `fx.get("league_id")` top-level (no mira `football_context`). La
     tabla `fixtures` del ledger real tiene `league_id` en **2328/2328** filas (confirmado por
     consulta directa). Los `fixtures[]` de `lote.json` (los dos lotes del 3-dic) **no** traen
     `league_id` en el nivel superior (confirma el hecho B). Conclusión para el Paso 2: la nueva
     `ingest_lote_observations` debe resolver `league_id`/`kickoff_utc` cruzando por `fixture_id`
     contra la tabla `fixtures` del propio ledger (ya tiene cobertura total), no desde el lote.
   - **(b) Clave única y `upsert_observation`**: `UNIQUE(fixture_id, selection_id)` en el esquema
     de `observations` (confirmado). `store.upsert_observation` (`store.py:740`) hace
     SELECT-then-INSERT/UPDATE explícito (no `ON CONFLICT`): en INSERT escribe todas las
     `_COLUMNS`; en UPDATE **solo** toca `_UPDATE_COLUMNS` = `(odd_last, odd_last_utc,
     p_market_fair_last, p_shadow_local_bias, p_model_raw, p_model_eff, ev_model,
     evaluation_lane, bet_authorized, stake_pct, source_cierre_sha256)` — ya excluye por diseño
     los campos de cierre (`llm_decision`, `llm_stake_pct`, `llm_ratifies`, `result`,
     `settlement_status`, `settled_utc`). Pero **sí** sobrescribe incondicionalmente
     `bet_authorized`/`stake_pct`/`ev_model`/`evaluation_lane`, que son justo los campos que una
     fila de `source_stage='cierre'` necesita proteger de un ingreso posterior de `prepare`. Por
     eso el Paso 2 **no puede reusar `upsert_observation` tal cual** para la ingesta de lote: se
     escribe una función dedicada (`upsert_lote_observation` en `store.py`, o SQL propio en
     `sync.ingest_lote_observations`) que primero lee `source_stage` de la fila existente y, si es
     `'cierre'`, solo completa columnas que estén `NULL`.
   - **(c) Marcador final / `liquidacion.json`**: `settle()` (`prematch_hour_batch.py:1907`)
     **exige `--confirm-external`** y llama a `_fetch_fixture` → API-Football `fixtures?id=` (red
     real) para obtener `score.fulltime.{home,away}`. **No existe ninguna fuente local del
     marcador final**: ni `fixtures` ni `api_fixture_stats` en el ledger tienen columnas de goles
     (`api_fixture_stats` solo trae tiros/corners/tarjetas/xG, no el resultado). La única fuente
     "local" posible es un `liquidacion.json` ya escrito por una corrida anterior real de
     `settle` (contiene `final_score: {hg, ag, status}`). **Verificado: `find outputs -name
     liquidacion.json` → 0 resultados.** Conclusión para el Paso 3: `settle_paper_observations`
     debe buscar `liquidacion.json` ya existentes bajo `outputs/**/<fixture_id>/liquidacion.json`
     (solo lectura) y, si no hay ninguno para un fixture, contarlo en `sin_marcador` — no hay
     manera de evitar que hoy el contador `sin_marcador` sea 100% con los datos del 3-dic.
   - **(d) Elección prefinalistas.json vs prefinalistas_quant_auto.json**: `_read_shortlist`
     (`prematch_hour_batch.py:802`) recibe `args.shortlist` como ruta **explícita** dada por quien
     invoca `hour-batch-research`/`hour-batch-refresh`; no existe hoy ninguna lógica de
     auto-selección entre los dos archivos. Hallazgo clave: el esquema de salida de
     `_build_auto_quant_shortlist` (línea 584, escribe `prefinalistas_quant_auto.json`) es
     **estructuralmente compatible** con el esquema que `_read_shortlist` valida
     (`{"packet_id","candidates":[{fixture_id, selection_id, role, case_for, lineup_condition,
     requires_confirmed_xi,...}]}`), y además `packet_id` puede derivarse del **directorio padre**
     de la ruta `--shortlist` (es `folder/packets/<packet_id>/prefinalistas.json`), sin necesitar
     leer el archivo roto/vacío primero. Esto hace viable el cambio mínimo del Paso 5 (ver allí).
   - **(e) Distribución de `blocking_reasons` (prefijo, sin los valores numéricos entre
     paréntesis) en los dos lotes del 3-dic — total 1438 opciones, 0 `bet_authorized`**:
     `CALIBRACION_NO_ACREDITADA`=1196, `DIVERGENCIA_MODELO_MERCADO_NO_VERIFICABLE`=658,
     `INCERTIDUMBRE_INFERIOR_EXCESIVA`=602, `EV_CENTRAL_INSUFICIENTE`=592,
     `COLA_EXTREMA_NO_ACCIONABLE`=494, `MUESTRA_GOLES_INSUFICIENTE`=397 (+ corners
     `MUESTRA_DETALLADA_CORTA_CORNERS`=15), `FUGA_PERIODO_PARCIAL_ALTA_VARIANZA`=364,
     `FUGA_1X2_MERCADO_EFICIENTE_SIN_MARGEN_CONSERVADOR`=304,
     `DIVERGENCIA_EXTREMA_MODELO_MERCADO`=111, `MARGEN_CASA_EXCESIVO`=57,
     `FUGA_CORNERS_UNDER_COLA_DERECHA`=15, `EV_INSUFICIENTE_PARA_STAKE_MINIMO`=2. Cruzando con
     `bet_engine/markets/staking_and_policy.py` (líneas 409-642): los únicos motivos "blandos"
     (calibración no acreditada / margen conservador insuficiente, tal como los describe la
     sección C del plan) son `CALIBRACION_NO_ACREDITADA` y `EV_CENTRAL_INSUFICIENTE`. Todos los
     demás son estructurales/duros (fugas, divergencia, muestra insuficiente, cola extrema,
     margen de casa excesivo, incertidumbre excesiva) y **nunca** se tratan como blandos en el
     Paso 4.
5. Criterio cumplido: progreso creado, 5 verificaciones respondidas, sin commit de código (solo
   este documento).

Commit: `934384fe` (`docs(plan-flujo): paso 0...`).

## PASO 1 — Devig multivía (RESULT_AND_GOALS, DOUBLE_CHANCE) — ESTADO: COMPLETO

Archivo tocado (limpio al empezar, comiteado normalmente): `bet_engine/markets/staking_and_policy.py`.

1. `compute_market_devig_map` generalizó `_register_group` con un parámetro `probability_mass`
   (default 1.0, idéntico al comportamiento previo). DOUBLE_CHANCE usa `probability_mass=2.0`
   porque las 3 selecciones son una cobertura redundante (Σ(1/odd) ≈ 2, no una partición que
   sume 1): `p_i = (1/odd_i)/(Σ(1/odd_j)/2)`, `overround = Σ(1/odd_j)/2 − 1`.
2. RESULT_AND_GOALS: escaneo dinámico de claves `result_and_goals_{resultado}_{over|under}_{línea}`
   agrupadas por línea; solo se registra una línea si las 6 claves están completas (nunca devig
   parcial), reutilizando `_register_group` con `probability_mass=1.0` (es una partición real de
   6 vías).
3. **EUROPEAN_HANDICAP_1X2 queda SIN devig** (hecho verificado, no forzado — regla 13): en los
   catálogos reales de ambos lotes la selección de empate de cada hándicap existe como literal
   (`"Hándicap empate - <equipo> (<línea>)"`, 58 apariciones) pero **su `canonical_key` está
   vacío** (`""`); nunca aparece en `odds_map`. El trío (local/empate/visitante) no es
   identificable hoy sin tocar el enlazado de mercados (asignación de `canonical_key`), que es
   un cambio de otro módulo y de mayor alcance que este paso. Documentado como pregunta
   pendiente para el usuario (ver sección de preguntas al final).
4. MAX_ACCEPTABLE_OVERROUND no necesitó tocarse: ya se aplica genéricamente sobre
   `devig_map[key]["overround"]` en el consumidor (`staking_and_policy.py` línea ~580),
   independiente de `market_way`, así que los nuevos grupos quedan cubiertos automáticamente.
5. Tests nuevos: `test/test_devig_multiway.py` (6 tests): trío DC con `p` conocidas y overround
   exacto; grupo RAG de 6 con suma de probabilidades 1.0; grupos incompletos (DC y RAG) →
   `{}`; dos líneas RAG independientes ambas registradas; regresión de 1X2/BTTS/O-U/AH
   inalterada.
6. Verificación con datos reales (los dos lotes del 3-dic): **336 opciones RESULT_AND_GOALS y 42
   DOUBLE_CHANCE obtienen `p_market_fair` nuevo** (coincide exactamente con lo esperado por el
   plan, ≈336 y ≈42). Overround medio RAG 19.9% (rango 17.4%-21.7%) y DC 5.9% (rango 5.5%-6.4%).
   El overround de RAG es alto (por encima de `MAX_ACCEPTABLE_OVERROUND`=10.5%), así que estas
   336 opciones seguirán bloqueadas por `MARGEN_CASA_EXCESIVO` aguas abajo — no se tocó esa
   constante (regla 7), solo se hizo el devig disponible.
7. Suite equivalente tras el cambio: 1323/22 fail/57 err (línea base 1317/22/57): sin
   regresiones, 6 tests nuevos OK.

Commit: `ab72b1a6` (`feat(devig): partición RESULT_AND_GOALS y cobertura DOUBLE_CHANCE`).

## PASO 2 — Ledger: observaciones "paper" de TODAS las opciones del lote — ESTADO: COMPLETO

Archivos editados in-place (ya sucios antes de empezar; **NO comiteados**, regla 10 — ver nota
al inicio de este documento):
- `bet_engine/ledger/store.py`: `SCHEMA_VERSION` → `"1.5-ledger"`; 7 columnas nuevas en
  `_COLUMNS`, `_OBS_COLUMN_TYPES` (migración aditiva `ALTER TABLE ADD COLUMN`, vía `init_db`
  existente) y en el `CREATE TABLE observations` del `_SCHEMA`: `tier`, `source_stage`,
  `blocking_reasons`, `raw_sample_n`, `effective_sample_n`, `calibration_level`, `packet_id`.
  Nueva tupla `_LOTE_REFRESH_COLUMNS` (columnas que `upsert_lote_observation` sí puede
  actualizar en una fila `prepare` existente) y `_CIERRE_OWNED_COLUMNS` (columnas que nunca se
  pisan si `source_stage='cierre'`). `_UPDATE_COLUMNS` (la de `upsert_observation`, usada por
  `ingest_cierre_doc`) ganó `"source_stage"` para que una fila que nació `prepare` quede
  marcada `cierre` en cuanto el cierre real la actualiza. Función nueva
  `get_fixture_league_id(db_path, fixture_id)` (lookup de solo lectura contra `fixtures`).
  Función nueva `upsert_lote_observation(db_path, row)`: INSERT normal si no existe la fila;
  si existe y `source_stage='cierre'`, solo rellena columnas `NULL` (nunca pisa cierre); si no,
  actualiza `_LOTE_REFRESH_COLUMNS` (nunca `odd_open*`/`p_market_fair_open`/claves de
  identificación del mercado).
- `bet_engine/ledger/sync.py`: función nueva `ingest_lote_observations(packet, db_path,
  *, tier_by_key=None)` — itera `fixtures[].priced_and_linked_options[]`, resuelve `league_id`
  cruzando con `fixtures` del ledger cuando el lote no lo trae (hecho verificado en Paso 0.a),
  construye la fila (incluye `blocking_reasons` serializado a JSON) y llama a
  `store.upsert_lote_observation`. Wiring: (a) `ingest_all_outputs` la llama justo después de
  `ingest_lote_doc` para cada `lote.json` encontrado (contadores `lote_obs_*` nuevos en
  `totals`), envuelta en `try/except Exception` con aviso impreso (regla 9); (b)
  `ingest_cierre_doc` ahora manda `"source_stage": "cierre"` en la fila que pasa a
  `upsert_observation`.
- `prematch_hour_batch.py`: el hook `_ledger_sync_prepare` (ya envuelto en
  `try/except Exception`, llamado desde `prepare()` justo después de escribir
  `prefinalistas_quant_auto.json`, exactamente donde pedía el paso) ahora también llama a
  `ingest_lote_observations(packet, db_path)` y reporta `observations +N/~M` en su línea de log.
- `tools/ledger_cli.py`: función `ingest_lote_observations(lote_path, db_path)` + subcomando
  `ingest-lote-observations --lote-json <ruta> [--db ...]`.
- `test/test_ledger_cli.py` y `test/test_prematch_hour_batch.py` (ya sucios): 2 aserciones
  ajustadas porque el comportamiento cambió de forma esperada (ver más abajo) — sin este ajuste
  la suite habría subido de 22 a 24 failures, violando la regla 5.

Archivo nuevo y limpio (comiteado): `test/test_ledger_lote_observations.py` (5 tests): 3
opciones (autorizada/bloqueada/sin-devig) → 3 filas con `tier` correcto; reingesta del mismo
lote → 0 inserciones nuevas, mismas filas (idempotencia, regla 11); `league_id` ausente en el
lote se resuelve cruzando `fixtures`; fila ya liquidada por cierre (`source_stage='cierre'`,
todas las columnas pobladas) → `skipped_cierre_protected`, nada se pisa (`odd_open`, `result`,
`llm_decision` se conservan); familia sin devig deja `p_market_fair_open` NULL en vez de
inventar un valor.

**Efecto colateral esperado y corregido en 2 tests preexistentes** (regla 4, corregido al primer
intento): al registrar ahora `hour-batch-prepare` todas las opciones del lote como `prepare`
antes de que el cierre las toque, dos tests que contaban inserciones/filas de `observations`
literalmente cambiaron de resultado sin que hubiera ningún bug:
- `test_ledger_cli.py::test_ingest_run_y_query`: `obs_inserted` pasó de 2 a 1 (la selección "A",
  presente en el `lote.json` de la prueba, ya llega insertada por `ingest_lote_observations`
  antes de que `ingest_cierre_doc` la encuentre, así que esta la cuenta como `updated`; solo "C",
  ajena al lote, es inserción nueva). Se añadieron aserciones sobre `lote_obs_inserted`/`obs_updated`.
- `test_prematch_hour_batch.py::test_early_refresh_reuses_packet_and_limits_shadow_to_independent_selection`:
  `len(obs_rows)` pasó de 1 a 2, porque el fixture de la prueba tiene 2 opciones priceadas y
  ambas quedan registradas desde `prepare` (antes solo se registraba la que llegaba a
  `comparisons` de cierre). Se ajustó la aserción para verificar las 2 filas y que la que
  coincide con `comparison["selection_id"]` tenga `source_stage='cierre'`.

Verificación real (`cp outputs/ledger/ledger.sqlite /tmp/ledger_prueba.sqlite`, regla 8):
ingesta de los dos `lote.json` del 3-dic → **1438 filas insertadas, 0 actualizadas, 0
`skipped_cierre_protected`** (coincide exactamente con lo esperado, ≈1438). `observations` queda
en 1448 filas totales (1438 nuevas + 10 preexistentes de `ingest_cierre`). **0 filas con
`league_id` NULL** tras la ingesta (se resolvió cruzando `fixtures`, que ya tenía cobertura
2328/2328). Distribución de `tier`: 1438 en `C` (0 `bet_authorized` en ambos lotes, como ya
sabíamos del Paso 0.e) y 10 en `NULL` (las filas preexistentes de cierre, que no pasan por esta
función). Reingesta del mismo `lote.json` sobre la misma copia → `inserted=0`, confirma
idempotencia también con datos reales.

Suite equivalente final (tras los 2 ajustes): 1328/22 fail/57 err (línea base 1317/22/57): sin
regresiones, 11 tests nuevos/ajustados OK.

Commit: `51bb64e9` (`test(ledger): cobertura de ingest_lote_observations (Paso 2)`) — solo el
test nuevo; la implementación vive sin commitear en los archivos ya sucios listados arriba.

## PASO 3 — Liquidación paper de observaciones — ESTADO: COMPLETO

Archivo nuevo y limpio (comiteado): `bet_engine/ledger/paper_settlement.py` ·
`settle_paper_observations(db_path, *, now_utc=None, min_hours_after_kickoff=3,
outputs_root=None)`. Elegí un módulo nuevo en vez de ampliar `sync.py` (que el plan ofrecía
como alternativa) precisamente para poder commitearlo limpio, dado el problema de la regla 10
documentado arriba. Diseño:
- Busca `liquidacion.json` ya escritos bajo `outputs_root.rglob("liquidacion.json")`,
  filtrando por `path.parent.name == str(fixture_id)` (es el layout real confirmado en el
  Paso 0.c: `.../refresh/<id>/<fixture_id>/liquidacion.json`). Nunca sale a red: si no hay
  ninguno para el fixture, la fila queda intacta (`sin_marcador`).
- Reutiliza `settle_goal_grid_selection` (mismo veredicto que usa `prematch_hour_batch.py::settle`
  real) y, sin duplicarlo, `bet_engine.ledger.sync._map_outcome` para el mapeo
  True→1/False→0/PUSH→(None,"VOID")/NOT_SUPPORTED→(None,"NOT_SUPPORTED").
- Selecciona de `observations` las filas con `result IS NULL AND settlement_status` vacío, y
  dentro de esas solo las que ya pasaron `kickoff_utc + min_hours_after_kickoff` (si no,
  `too_early`, no se tocan). Cachea el marcador por `fixture_id` dentro de la misma corrida.
- Idempotente: una fila ya liquidada no vuelve a entrar en el `SELECT` (tiene `result`/
  `settlement_status` no NULL), así que una segunda corrida no la recuenta.

Wiring (archivos ya sucios, editados in-place, **NO comiteados**, regla 10):
- `tools/ledger_cli.py`: import de `paper_settlement`, función `settle_paper(db_path,
  now_utc=None)` y subcomando `settle-paper [--now-utc] [--db]`.
- `prematch_hour_batch.py::_ledger_sync_settlement` (el hook ya existente, llamado desde
  `settle()` tras escribir `liquidacion.json`, ya envuelto en `try/except Exception`, regla 9):
  ahora también llama a `settle_paper_observations(db_path, outputs_root=root/"outputs")`
  justo después de `ingest_settlement_file`, porque el `liquidacion.json` recién escrito es una
  fuente local más de marcador para otras observaciones pendientes del mismo fixture.

Tests nuevos (archivo limpio, comiteado): `test/test_ledger_paper_settlement.py` (5 tests):
marcador 2-1 liquida las 4 familias soportadas con el resultado exacto que pedía el plan
(`over_2_5_goals=1`, `btts_yes=1`, `result_and_goals_home_win_over_2_5=1`,
`double_chance_x2=0`); familia no soportada (`EUROPEAN_HANDICAP_1X2`) → `NOT_SUPPORTED`,
`result` queda NULL; sin `liquidacion.json` → `sin_marcador`, fila intacta; kickoff reciente →
`too_early`, fila intacta; segunda corrida sobre una fila ya liquidada no la recuenta
(idempotencia, regla 11).

Verificación real (regla 8, misma copia `/tmp/ledger_prueba.sqlite` del Paso 2, ya con las 1448
filas): `settle_paper_observations` → **`sin_marcador: 1448`** en las 1448 filas, `settled=0`,
`not_supported=0`. Confirma exactamente lo anticipado en el Paso 0.c: no existe ningún
`liquidacion.json` real en `outputs/` todavía (0 resultados de `find`), así que hoy esta
función no puede liquidar nada con datos reales — es el comportamiento correcto, no una falla.

Suite equivalente: 1333/22 fail/57 err (línea base 1317/22/57): sin regresiones, 5 tests
nuevos OK.

Commit: `ec4cfa78` (`feat(ledger): liquidación paper de observaciones sin red (Paso 3)`).

## PASO 4 — Nivel B exploratorio (stake 0, solo registro) — ESTADO: COMPLETO

Archivo editado in-place (ya sucio, **NO comiteado**, regla 10): `prematch_hour_batch.py`.
- Constantes nuevas: `EXPLORATORY_SOFT_BLOCKS = {"CALIBRACION_NO_ACREDITADA",
  "EV_CENTRAL_INSUFICIENTE"}` (exactamente el inventario del Paso 0.e cruzado con
  `staking_and_policy.py`), `EXPLORATORY_MAX_ODD=4.20`, `EXPLORATORY_MIN_EV=0.05`,
  `EXPLORATORY_MIN_SAMPLE_N=8`, `MAX_EXPLORATORY_CANDIDATES=3`.
- Función nueva `_build_exploratory_tier(packet)`: filtra opciones NO autorizadas, sin
  `leak_guard_blocked`, cuyo conjunto de prefijos de `blocking_reasons` sea subconjunto de
  `EXPLORATORY_SOFT_BLOCKS` (nunca vacío: una opción sin ningún `blocking_reason` no entra,
  caso defensivo que no debería darse en la práctica) y con `ev_model >= 0.05`,
  `ev_conservative_low > 0`, cuota `<= 4.20`, `min(raw_sample_n, effective_sample_n) >= 8`.
  Ordena por EV descendente (empates por `fixture_id`/`selection_id` para determinismo),
  dedupe por `(fixture_id, correlation_axis)` y corta en 3. `stake_pct` del documento de
  salida siempre `0.0`.
- Wiring en `prepare()`: escribe `exploratorios_paper.json` (mismo patrón que
  `prefinalistas_quant_auto.json`) justo después de este último, y pasa sus candidatos a
  `_ledger_sync_prepare(..., exploratory_candidates=...)`, que a su vez construye
  `tier_by_key` y lo reenvía a `ingest_lote_observations` (Paso 2) para marcar esas filas
  `tier='B'` en `observations`.

Test nuevo y limpio (comiteado): `test/test_hour_batch_exploratory_tier.py` (12 tests):
candidato blando elegible entra; un bloqueo duro junto a uno blando excluye (nunca basta con
que *alguno* sea blando); `leak_guard_blocked` excluye; `bet_authorized` excluye; EV central,
EV conservador, muestra y cuota insuficientes excluyen cada uno por separado; tope de 3 y 1 por
eje/partido (se queda con el mejor EV del eje repetido); determinismo (mismo input dos veces →
mismo output); sin ningún `blocking_reason` no entra.

Verificación real: los dos lotes del 3-dic dan **0 candidatos Nivel B en ambos** — coincide con
lo que anticipaba el plan ("esperable: 0–4 y probablemente vacío por bloqueos duros; está
bien"): en este lote los bloqueos duros (fugas, muestra insuficiente, cola extrema, divergencia)
dominan sobre los 1438 no autorizados, así que casi ninguno tiene *únicamente* un bloqueo blando.

Suite equivalente: 1345/22 fail/57 err (línea base 1317/22/57): sin regresiones, 12 tests
nuevos OK.

Commit: `6c7324ca` (`test(hour-batch): cobertura de _build_exploratory_tier (Paso 4)`).

## PASO 5 — El motor como selector por defecto; el LLM de Fase 1 solo filtra — ESTADO: COMPLETO
## (subpunto 3, reducir el encargo, OMITIDO — ver más abajo)

Archivo editado in-place (ya sucio, **NO comiteado**, regla 10): `prematch_hour_batch.py`,
función `_read_shortlist`.

1. **(a) Shortlist vacío o ausente → usa el del motor.** Antes de validar nada, se deriva
   `auto_path = resolved.parent / "prefinalistas_quant_auto.json"` (viable porque
   `packet_id` es literalmente el nombre de esa carpeta — verificado en el Paso 0.d — así que
   no hace falta leer `prefinalistas.json` para saber dónde está el auto-shortlist). Si
   `prefinalistas.json` no existe, o existe pero su `candidates` está vacío, y el auto-shortlist
   tiene candidatos, se sustituye `resolved`/`raw` por los del auto-shortlist y se imprime un
   aviso. El resto de la función (validación de esquema, de `packet_id`, de cada candidato, de
   pertenencia al lote) corre exactamente igual sobre el contenido sustituido.
2. **(b) Shortlist con candidatos → el LLM solo filtra.** Tras extraer `candidates` del
   documento (y solo si `auto_keys` no está vacío y no se usó ya el propio auto-shortlist), se
   recorre la lista y se descarta (con aviso explícito) cualquier candidato **bien formado**
   cuyo `(fixture_id, selection_id)` no esté en el conjunto de claves del auto-shortlist. Un
   candidato **mal formado** (p.ej. `fixture_id` no es `int`) nunca se filtra en silencio: pasa
   intacto al bucle de validación de siempre, que sigue lanzando `INVALID_HOUR_CANDIDATE` —
   verificado explícitamente con un test dedicado, para que este paso nunca debilite la
   validación existente.
3. **Decisión de diseño no prevista en el enunciado, pero correcta y verificada**: cuando el
   auto-shortlist del motor tiene **0 candidatos** (el caso típico: en ambos lotes reales del
   3-dic, con 0 `bet_authorized`, `_build_auto_quant_shortlist` también da 0), `auto_keys` es un
   `set()` vacío, que es *falsy* en Python — así que la condición `if auto_keys and ...` no
   filtra nada y se preserva el criterio íntegro del LLM de Fase 1. Alternativa descartada:
   aplicar la regla al pie de la letra habría significado que, cada vez que el motor no
   autoriza nada (que es la situación más común hoy), se rechazarían TODOS los candidatos del
   LLM — vaciando `hour-batch-research`/`hour-batch-refresh` de contenido útil justo cuando más
   se necesita el filtro cualitativo. Mantener el criterio del LLM cuando el motor no ofrece
   nada es consistente con el espíritu del Carril 2 (props/mercados tácticos que el motor no
   modela) y no contradice "el motor es el selector por defecto": seguirá habiendo cero
   `prefinalistas_quant_auto.json` que completar, así que no hay nada que el motor "seleccionó"
   que el LLM esté pisando.
4. **Subpunto 3 (reducir `encargo_analista_codex_argon.md`) — OMITIDO explícitamente** (regla
   13 del plan lo permite: "si esto complica el formato que esperan los tests, omite este
   subpunto y anótalo"). Varios tests de `test_prematch_hour_batch.py` verifican literales
   exactos de ese encargo (líneas, rutas, texto de las reglas de revisión de mercado);
   reescribirlo para resumir en vez de volcar todas las opciones es un cambio de alcance propio
   (tocaría `_market_review_rules`, el bucle de `lines.extend` por fixture y probablemente
   `_evidence_only_packet`) y de riesgo desproporcionado para un subpunto que el propio paso
   marca como opcional ("cuando sea simple"). Pregunta pendiente para el usuario, no aplicada.

Test nuevo y limpio (comiteado): `test/test_hour_batch_shortlist_selector.py` (6 tests): usa
auto-shortlist si `prefinalistas.json` no existe; usa auto-shortlist si está vacío; el LLM
filtra pero no añade frente al motor; un candidato malformado sigue fallando aunque haya
auto-shortlist; sin auto-shortlist en el paquete el comportamiento es idéntico al de antes;
sin auto-shortlist y sin `prefinalistas.json` sigue fallando con el mismo error de siempre.

Suite equivalente: 1351/22 fail/57 err (línea base 1317/22/57): **sin regresiones** — en
particular, los flujos reales de `hour-batch-research`/`hour-batch-refresh` ya existentes en
`test_prematch_hour_batch.py` (que sí generan `prefinalistas_quant_auto.json` real vía
`prepare()`) siguen pasando sin tocarlos, confirmando en la práctica el punto 3 de arriba: sus
paquetes sintéticos tampoco autorizan nada, así que el auto-shortlist les sale vacío y el
filtro no actúa.

Commit: `06d7694a` (`test(hour-batch): el motor como selector por defecto del shortlist (Paso 5)`).

## PASO 6 — Chequeo de plausibilidad con la tabla (solo anotación) — ESTADO: COMPLETO

**No se omitió**: se verificó primero que `football_context.standings` sí tiene datos
suficientes en los lotes reales del 3-dic (15 fixtures, 17 lados con `status: "AVAILABLE"`,
`points` y `played`, hasta 30 partidos jugados en algunos casos) — el paso procedió.

Archivo nuevo y limpio (comiteado): `bet_engine/markets/plausibility.py` ·
`plausibility_flag(option, football_context) -> "CONTRADICE_TABLA" | None`. Cubre
MATCH_RESULT_1X2 (`home_win`/`away_win`; `draw` no tiene lado y no marca),
DOUBLE_CHANCE (`double_chance_1x`→home, `double_chance_x2`→away; `double_chance_12` no tiene
lado), y cualquier familia con "HANDICAP" en el nombre por sufijo `_home`/`_away` de la clave
(cubre `EUROPEAN_HANDICAP_1X2`, aunque hoy esa familia no tenga devig por el hallazgo del Paso
1). Decisión de interpretación documentada: "el lado que `p_model_raw` favorece" se tomó como
`p_model_raw > 0.5` para esa selección (el modelo dice que ese lado es más probable que no),
no simplemente "el lado que esta selección representa" — si no, se habría marcado cualquier
opción de un lado claramente perdedor según el propio modelo, lo que no es una contradicción
sino que el modelo y la tabla coinciden. Con eso, y ambos lados con `>= 8` partidos jugados,
marca si la brecha de puntos-por-partido del rival sobre el lado favorecido es `>= 0.75`. Nunca
bloquea, nunca toca `bet_authorized`/`stake_pct`: solo anota.

Integración (archivos ya sucios, editados in-place, **NO comiteados**, regla 10):
- `bet_engine/ledger/store.py`: columna nueva `plausibility_flag TEXT` en `_COLUMNS`,
  `_OBS_COLUMN_TYPES` (migración aditiva), `_LOTE_REFRESH_COLUMNS` y el `CREATE TABLE`;
  `SCHEMA_VERSION` → `"1.6-ledger"`.
- `bet_engine/ledger/sync.py`: `ingest_lote_observations` ahora calcula
  `plausibility_flag(opt, fx.get("football_context"))` por cada opción y lo guarda en la fila.

Tests nuevos y limpios (comiteados): `test/test_market_plausibility.py` (11 tests): marca
`CONTRADICE_TABLA` con brecha real; no marca con brecha pequeña; no marca si el modelo no
favorece ese lado (`p_model_raw <= 0.5`); empate y doble-oportunidad "12" sin lado no marcan;
doble-oportunidad "1X" sí toma partido por home; hándicap por sufijo; menos de 8 partidos
jugados no marca; `standings` no disponibles no marca; familia no cubierta (BTTS) no marca;
sin `football_context` no rompe. Además, un test nuevo en `test/test_ledger_lote_observations.py`
(ya comiteado en el Paso 2; esta sesión le añade un caso) verifica que el flag se propaga desde
`football_context` hasta la fila de `observations`.

Verificación real (copia `/tmp/ledger_prueba.sqlite`): de las 1448 observaciones de los dos
lotes del 3-dic, **3 quedan marcadas `CONTRADICE_TABLA`** (el resto, `NULL`).

Suite equivalente: 1363/22 fail/57 err (línea base 1317/22/57): sin regresiones, 12 tests
nuevos OK.

Commit: `1a60dd0f` (`feat(markets): chequeo de plausibilidad contra la tabla (Paso 6)`).

## PASO 7 — Informe del ledger: ¿el modelo bate al mercado? ¿el LLM aporta? — ESTADO: COMPLETO

Archivos: `bet_engine/ledger/metrics.py` (limpio antes de esta sesión → editado y comiteado),
`tools/ledger_cli.py` (ya sucio desde antes → editado in-place, NO comiteado), test nuevo.

1. **`bet_engine/ledger/metrics.py`** (comiteado): dos funciones puras nuevas, sin tocar las
   existentes (`summarize`/`roi_flat`/`bootstrap_ci`/etc. intactas):
   - `accreditation_progress(rows)`: cuenta filas liquidadas (`result` no nulo) por
     `market_family` y por `league_id`, e importa (nunca copia) `LIMITED_MIN_AGGREGATE_OOS_N`
     (500) y `ACCREDITED_MIN_LEAGUE_OOS_N` (200) desde `bet_engine.markets.calibration_accreditation`
     para marcar `acreditable`/`faltan` por grupo. `league_id` nulo cuenta como `"DESCONOCIDA"`.
   - `llm_value_added(rows, *, min_n=30)`: de las filas con `llm_decision` no nulo, separa
     `llm_ratifies==1` (ratificadas) de `llm_ratifies==0` (vetadas) y calcula `roi_flat` de cada
     grupo; además compara ROI de "solo motor" (`bet_authorized==1` y liquidada) frente a
     "motor + veto LLM" (las mismas, excluyendo las que el LLM vetó). Si un grupo tiene
     `n < min_n`, reporta el string `"INSUFICIENTE"` en lugar de cifras (tal cual pide el punto 4
     del paso).
2. **`tools/ledger_cli.py`** (editado in-place, no comiteado — ya estaba `M` desde antes de esta
   sesión):
   - `build_report(db_path, *, min_n=30, tier=None, since=None, only_settled=False)`: construye
     `where_sql`/`params` con `store.fetch_rows` (nunca texto externo) para `tier = ?`,
     `kickoff_utc >= ?` y `result IS NOT NULL`; añade al diccionario de salida
     `"progreso_acreditacion": metrics.accreditation_progress(rows)` y
     `"llm": metrics.llm_value_added(rows, min_n=min_n)`.
   - Subcomando `report`: tres flags nuevos `--tier {A,B,C}`, `--since YYYY-MM-DD`,
     `--only-settled`, pasados a `build_report`. Docstring del módulo actualizado con el uso.
3. Tests nuevos y limpios (comiteados): `test/test_ledger_metrics_accreditation.py` (8 tests):
   los umbrales se leen del módulo de acreditación (no se copian); cuenta solo liquidadas por
   familia/liga; `acreditable=True` al alcanzar el umbral; `league_id` nulo → `"DESCONOCIDA"`;
   sin decisiones LLM reporta 0; `n` bajo `min_n` → `"INSUFICIENTE"`; `n` suficiente → ROI
   numérico (dict); el veto LLM excluye correctamente esas filas de "motor + veto LLM".
4. Verificación real (`/tmp/ledger_prueba.sqlite`, copia ya existente de pasos previos):
   `report` corre sin error con y sin los tres filtros combinados (`--tier C --only-settled
   --since 2026-01-01`). Como ninguna de las 1448 observaciones de los dos lotes del 3-dic está
   liquidada (no hay marcador final: hallazgo ya documentado en Pasos 0/3), `progreso_acreditacion`
   y `llm` devuelven estructuras vacías/`"INSUFICIENTE"` — comportamiento esperado, no un fallo.
5. Suite equivalente: **1371/22 fail/57 err/86 skipped** (línea base 1317/22/57/86; Paso 6 tenía
   1363): +8 tests nuevos, mismos 22 fallos y 57 errores preexistentes. Sin regresiones.

Commit: `5056686a` (`feat(ledger): progreso de acreditación y aporte del LLM en el informe
(Paso 7)`). Cambios no comiteados en `tools/ledger_cli.py` documentados en el punto 2 de arriba
(el usuario los revisará junto con el resto del archivo cuando decida commitearlo).

## PASO 8 — Ventana de `p_model_raw` autorizable por cuota (umbrales, solo lectura) — ESTADO: COMPLETO

Archivos: `tools/limitada_window.py` (nuevo), `test/test_limitada_window.py` (nuevo),
`docs/REVISION_UMBRALES.md` (nuevo). **Ningún umbral de `staking_and_policy.py` ni de
`calibration_accreditation.py` fue modificado** (regla 7); el script solo los importa.

1. `tools/limitada_window.py::authorized_window(odd, *, calibration_level, min_ev)` reproduce en
   forma cerrada las dos puertas de `evaluate_collective_quant_policy` que determinan si una
   `p_model_raw` autoriza la apuesta a una cuota dada: divergencia modelo-mercado (
   `MAX_MODEL_MARKET_DIVERGENCE`=0.20 o `LIMITED_MAX_MODEL_MARKET_DIVERGENCE`=0.12) y EV mínimo
   sobre `p_eff` (encogido con `LIMITED_MARKET_SHRINK_MODEL_WEIGHT`=0.50 si la calibración es
   `LIMITADA`). `min_ev` = 0.05 para `GOALS_FT` (y familias de la misma grilla) o 0.06 para el
   resto, igual que en el motor. `p_market_fair` se aproxima como `1/odd` (caso de margen cero);
   documentado como limitación 1.
2. `build_table(odds)` cubre las 4 combinaciones (`ACREDITADA`/`LIMITADA` × `GOALS_FT`/`OTRAS`)
   por cada cuota. CLI con `--step` y `--format table|json`.
3. **No modela** el piso de stake por Kelly (`MIN_SINGLE_STAKE_PCT`/`compute_kelly_stake_pct`):
   documentado como limitación 2 en `docs/REVISION_UMBRALES.md` — puede angostar aún más la
   ventana real.
4. Tests nuevos y limpios (comiteados): `test/test_limitada_window.py` (8 tests): `ACREDITADA`
   usa la divergencia amplia real; `LIMITADA` usa la angosta real; `LIMITADA` siempre ≤
   `ACREDITADA` en ancho; subir `min_ev` angosta la ventana; el ancho nunca es negativo; cuota
   ≤1.0 rechazada; `build_table` cubre las 4 combinaciones; el límite por EV con `w=1.0`
   coincide con `(1+min_ev)/odd`.
5. Verificación real: tabla completa 1.50-4.20 (paso 0.25) generada y revisada
   (`GOALS_FT`/`ACREDITADA` va de 16.67 a 18.81 pp de ancho; `GOALS_FT`/`LIMITADA` va de 5.34 a
   9.62 pp). Ninguna cuota del rango produce ventana vacía. Tabla completa y lectura en
   `docs/REVISION_UMBRALES.md`.
6. Suite equivalente: **1379/22 fail/57 err/86 skipped** (línea base 1317/22/57/86; Paso 7 tenía
   1371): +8 tests nuevos, mismos 22 fallos y 57 errores preexistentes. Sin regresiones.
7. `docs/REVISION_UMBRALES.md` cierra con una propuesta de regla de decisión (no aplicada: no se
   encontró evidencia de bloqueo sistemático en el rango tabulado) y **3 preguntas pendientes**
   para el usuario (usar `p_market_fair` real de un catálogo; modelar el piso de Kelly; extender
   a familias con frenos anti-fuga propios).

Commit: `69d8527d` (`docs(umbrales): tabula la ventana de p_model_raw autorizable por cuota
(Paso 8)`).

## PASO 9 — Documentación del flujo — ESTADO: COMPLETO

Archivos: `docs/PREMATCH_STEPS_RUNBOOK.md`, `docs/LEDGER_Y_CLV.md`, `CLAUDE.md`, `AGENTS.md`.
**Los 4 ya estaban `M` (sucios) desde antes de esta sesión** (ver PREEXISTENTE_SUCIO arriba):
editados in-place, **ninguno comiteado** en este paso, por la regla 10.

1. `docs/PREMATCH_STEPS_RUNBOOK.md`: nueva subsección "Registro ampliado del ledger, Nivel B
   exploratorio y selector por defecto del motor (Pasos 2-7 de PLAN_CORRECCION_FLUJO.md)" al
   final de la sección 4 (antes de "Márgenes efectivos"), explicando: registro "paper" de
   TODAS las opciones del lote (`tier`, `plausibility_flag`, protección de filas ya liquidadas
   por el cierre), Nivel B exploratorio como solo-registro, el motor como selector por defecto
   de shortlist con el *fallback* a comportamiento legado si su propio auto-shortlist también
   sale vacío, y los nuevos filtros/secciones de `ledger_cli.py report`.
2. `docs/LEDGER_Y_CLV.md`: añadidos los comandos `ingest-lote-observations` y `settle-paper` a
   la lista de uso; descripción de ambos; `report` documentado con `--tier`/`--since`/
   `--only-settled` y las secciones `progreso_acreditacion`/`llm`; nota en "Limitaciones" de
   que el Nivel B y `plausibility_flag` son solo-registro; corregida la versión de esquema
   citada en la cabecera (`1.4-ledger` → `1.6-ledger`, ya desactualizada antes de esta sesión).
3. `CLAUDE.md`: nueva sección 5 (apéndice, tras el bloque de decisión) resumiendo en 1 párrafo
   que el registro ampliado y el Nivel B nunca autorizan nada por sí mismos, y la regla del
   selector por defecto con su excepción documentada.
4. `AGENTS.md`: nueva sección 7 con el mismo resumen, en el estilo de ese archivo.
5. Verificación: cambios puramente documentales; no se tocó código. Suite equivalente re-corrida
   de todas formas por disciplina: **1379/22 fail/57 err/86 skipped** (idéntica al Paso 8, como
   se esperaba). Sin regresiones.

Sin commit (los 4 archivos ya estaban sucios; el usuario revisará y commiteará estos párrafos
junto con el resto de sus cambios pendientes en esos archivos cuando decida).

## PASO 10 — Verificación final — ESTADO: COMPLETO

1. **Suite equivalente vs. línea base**: línea base real (Paso 0) 1317/22/57/86. Medición final
   de esta sesión: **1379 tests / 22 failures / 57 errors / 86 skipped** (+62 tests nuevos de
   los Pasos 1-8, mismos 22/57/86 preexistentes en todo el recorrido). **Ningún paso aumentó
   fallos ni errores respecto a la línea base.**
2. **Ciclo real completo sobre copia fresca** (`cp outputs/ledger/ledger.sqlite
   /tmp/ledger_prueba.sqlite`, 139 MB):
   - `ingest-lote-observations` con el lote 17:00 (`.../2026-12-03_1700/packets/
     db4afcf6ac0241bcbb70ad98531eb37c/lote.json`): `{"inserted": 650, "updated": 0,
     "skipped_cierre_protected": 0}`.
   - Con el lote 19:00 (`.../2026-12-03_1900/packets/81eb0528fd9f4c62b73fbb0138fe3838/
     lote.json`): `{"inserted": 788, "updated": 0, "skipped_cierre_protected": 0}`. Total
     **1438** filas nuevas (650+788), igual a la cifra esperada documentada en el Paso 2.
   - **Idempotencia confirmada**: reingestar el lote 17:00 una segunda vez da `{"inserted": 0,
     "updated": 650, ...}` — no duplica filas.
   - `settle-paper --now-utc 2026-12-05T00:00:00Z`: `{"settled": 0, "void": 0,
     "not_supported": 0, "sin_marcador": 1448, "too_early": 0}` — confirma otra vez que
     **ninguno de los dos lotes del 3-dic tiene marcador final disponible todavía** (hallazgo ya
     documentado en Pasos 0/3; sin `--now-utc` futuro, la mayoría sale `too_early` porque el
     kickoff+3h real aún no pasó al momento de esta verificación).
   - Inventario final de las 1438 filas nuevas: `tier` = `C` en las 1438 (ninguna `A`/`B`,
     coherente con el hallazgo de 0 autorizadas y 0 exploratorias de los Pasos 1/4);
     `plausibility_flag = CONTRADICE_TABLA` en exactamente **3** (igual que el Paso 6);
     `source_stage = "prepare"` en las 1438 (las 10 filas restantes del ledger real, con
     `tier`/`source_stage` `NULL`, son filas de cierre anteriores a la columna `source_stage`).
   - `report --db /tmp/ledger_prueba.sqlite` corre sin error sobre las 1448 filas totales;
     `total.n` (liquidadas) = 0, `progreso_acreditacion` y `llm` vacíos/`"INSUFICIENTE"` —
     comportamiento esperado, no un fallo, dado que no hay marcador.
3. **`git status --short` final**: sin archivos nuevos sin explicar. La lista de `M`/`??`
   coincide exactamente con la `PREEXISTENTE_SUCIO` documentada al inicio **más** los archivos
   nuevos y limpios creados y comiteados por esta sesión (que ya no aparecen porque están
   comiteados): `bet_engine/markets/staking_and_policy.py` (Paso 1, ya no sucio porque esta
   sesión lo comiteó), `bet_engine/ledger/metrics.py` (Paso 7, idem),
   `bet_engine/ledger/paper_settlement.py`, `bet_engine/markets/plausibility.py`,
   `tools/limitada_window.py` y sus tests, todos comiteados y por tanto ausentes del
   `git status` de archivos pendientes. Ningún archivo quedó tocado y sin documentar.

Sin commit propio de código (verificación de solo lectura); el avance de este paso se registra
en este mismo documento.

---

# E. Reporte final

## E.1 — Tabla de pasos

| Paso | Estado | Commit(s) principal(es) | Nota |
|---|---|---|---|
| 0 — Línea base y verificaciones | COMPLETO | `934384fe` | Línea base real medida: 1317/22/57/86 (difiere de la declarada 1284/23/55/82; adoptada por regla 13). |
| 1 — Devig multivía (RAG/DC) | COMPLETO | `ab72b1a6` | `EUROPEAN_HANDICAP_1X2` NO implementado: el empate no tiene `canonical_key` verificable en catálogos reales. |
| 2 — Registro "paper" de todas las opciones | COMPLETO | `51bb64e9` (test; `store.py`/`sync.py`/`ledger_cli.py`/`prematch_hour_batch.py` editados in-place, no comiteados) | 1438 filas nuevas verificadas en los dos lotes reales. |
| 3 — Liquidación paper sin red | COMPLETO | `ec4cfa78` | `sin_marcador=1448`: ningún fixture de los dos lotes tiene marcador final todavía. |
| 4 — Nivel B exploratorio (solo registro) | COMPLETO | `6c7324ca` (`prematch_hour_batch.py` editado in-place) | 0 candidatos en ambos lotes reales (ninguna opción con bloqueo blando cumple cuota/EV/muestra). |
| 5 — Motor como selector por defecto | COMPLETO | `06d7694a` (`prematch_hour_batch.py` editado in-place) | Subpunto 3 del paso (reducir el encargo) **OMITIDO** deliberadamente: fuera de alcance mínimo viable. `auto_keys` vacío conserva el comportamiento legado dirigido por el LLM. |
| 6 — Chequeo de plausibilidad vs. tabla | COMPLETO | `1a60dd0f` (`sync.py` editado in-place) | 3/1448 filas marcadas `CONTRADICE_TABLA`; nunca bloquea, solo anota. |
| 7 — Informe ledger: modelo vs. mercado, acreditación, LLM | COMPLETO | `5056686a` (`tools/ledger_cli.py` editado in-place) | Sin filas liquidadas reales aún: `progreso_acreditacion`/`llm` corren pero salen vacíos/`INSUFICIENTE`. |
| 8 — Ventana de `p_model_raw` por cuota (umbrales) | COMPLETO | `69d8527d` | Ningún umbral modificado; sin evidencia de bloqueo sistemático 1.50-4.20. |
| 9 — Documentación del flujo | COMPLETO | sin commit (4 archivos ya sucios, editados in-place) | `PREMATCH_STEPS_RUNBOOK.md`, `LEDGER_Y_CLV.md`, `CLAUDE.md`, `AGENTS.md`. |
| 10 — Verificación final | COMPLETO | sin commit (verificación de solo lectura) | Ciclo real completo sobre copia fresca de `ledger.sqlite`; `git status` final limpio de sorpresas. |

Commits de progreso (`docs/PLAN_PROGRESO_FLUJO.md`): `934384fe`, `2ad9802d`, `13748fcc`,
`fc6f3cdb`, `716cd7b6`, `00acb077`, `584f54f5`, `2c77a89d`, `1d7385f1`, `be8d459c`.

## E.2 — Tests antes/después

**Antes** (línea base real medida en Paso 0, mismo runner equivalente, mismo guard de
`outputs/`): **1317 tests / 22 failures / 57 errors / 86 skipped.**
**Después** (tras los Pasos 1-8, que son los únicos que añaden tests): **1379 tests / 22
failures / 57 errors / 86 skipped.** +62 tests nuevos (6+6+5+12+6+11+8+8), **mismos 22 fallos y
57 errores preexistentes en todo el recorrido — ningún paso aumentó fallos ni errores.**

## E.3 — Cifras reales de verificación

- Devig (Paso 1): grupos `RESULT_AND_GOALS` y `DOUBLE_CHANCE` verificados contra catálogos
  reales (336 RAG / 42 DC con `p_market_fair` nuevo).
- Ledger "paper" (Paso 2/10): **1438** filas nuevas insertadas de los dos lotes reales del
  3-dic (650 del lote 17:00 + 788 del lote 19:00); reingesta idéntica → `inserted=0`.
- Liquidación paper (Paso 3/10): **1448/1448** observaciones sin marcador disponible
  (`sin_marcador`); 0 liquidadas.
- Nivel B exploratorio (Paso 4): **0** candidatos en ambos lotes reales.
- Plausibilidad (Paso 6/10): **3/1448** filas `CONTRADICE_TABLA`.
- Ventana de umbrales (Paso 8): ancho `GOALS_FT`/`ACREDITADA` 16.67→18.81 pp; `GOALS_FT`/
  `LIMITADA` 5.34→9.62 pp, cuotas 1.50→4.20; ninguna ventana vacía en ese rango.

## E.4 — Preguntas pendientes para el usuario

1. **Paso 1**: `EUROPEAN_HANDICAP_1X2` no tiene devig de 3 vías porque la selección de empate
   carece de `canonical_key` verificable en los catálogos reales inspeccionados. ¿Se quiere
   investigar si existe otro campo para identificarla, o se acepta que este grupo quede sin
   `p_market_fair` hasta entonces?
2. **Paso 5**: se omitió el subpunto 3 (reducir el encargo cualitativo cuando el motor ya
   autoriza candidatos) para mantener el cambio mínimo y no alterar el contrato del encargo
   Markdown que ya leen los agentes externos. ¿Se quiere abordar esa reducción como un paso
   aparte, con su propio encargo de verificación?
3. **Paso 8**: la tabulación de la ventana de `p_model_raw` usa `p_market_fair ≈ 1/odd` (margen
   cero) y no modela el piso de stake por Kelly. ¿Interesa una versión con el `p_market_fair`
   real de un catálogo concreto, o con el piso de Kelly incorporado, antes de decidir si algún
   umbral merece revisión?
4. **Paso 9**: los 4 archivos de documentación tocados (`PREMATCH_STEPS_RUNBOOK.md`,
   `LEDGER_Y_CLV.md`, `CLAUDE.md`, `AGENTS.md`) ya estaban sucios antes de esta sesión y los
   párrafos nuevos quedaron sin commitear junto al resto de cambios previos de esos archivos.
   ¿Se revisan y commitean junto con el resto del trabajo pendiente en ellos, o se prefiere que
   una próxima sesión los separe primero?

## E.5 — Archivos con cambios sin commitear y por qué

Exactamente los que ya estaban `PREEXISTENTE_SUCIO` al empezar esta sesión (ver sección al
inicio de este documento), algunos de ellos además editados in-place por los pasos de este plan
(regla 10: nunca se incluyen en un commit de esta sesión, se documenta qué cambió en cada paso):

- **Editados in-place por este plan, sin commitear**: `bet_engine/ledger/store.py` (Pasos 2/6),
  `bet_engine/ledger/sync.py` (Pasos 2/3/6), `tools/ledger_cli.py` (Pasos 2/3/7),
  `prematch_hour_batch.py` (Pasos 2/3/4/5), `test/test_ledger_cli.py` (Paso 2, 1 aserción
  corregida), `test/test_prematch_hour_batch.py` (Paso 2, 1 aserción corregida), `CLAUDE.md`
  (Paso 9), `AGENTS.md` (Paso 9), `docs/PREMATCH_STEPS_RUNBOOK.md` (Paso 9),
  `docs/LEDGER_Y_CLV.md` (Paso 9).
- **Sucios desde antes, no tocados por este plan**: el resto de la lista de `git status` inicial
  (`AGENTS.md`* ya contado arriba, `bet_engine/acquisition/api_client.py`,
  `bet_engine/analytics/early_tactical_scout.py`, `bet_engine/context/research_parser.py`,
  `bet_engine/orchestration/multi_orchestrator.py`, `config/competition_registry.json`, varios
  `docs/*.md` y `docs/verification_manual_execution*.json`,
  `instructions/analysis_instructions.txt`, `motor_probabilistico.py`,
  `prematch_ai_packager.py`, `prematch_multi.py`, `prematch_opportunity_scanner.py`,
  `prematch_phase1.py`, `prematch_prospective_trial.py`, `prematch_release.py`,
  `prematch_runtime.py`, `prematch_steps.py`, `prematch_tactical_intelligence_v1050.py`, varios
  `test/test_*.py` adicionales, `validate_prematch.py`, las eliminaciones
  `docs/google_apps_script_sheets_sync.gs`/`prematch_sheets_sync.py`/
  `test/test_prematch_sheets_sync.py`) y los archivos nuevos sin commitear de sesiones previas
  (`.repomixignore`, `bet_engine/ledger/cache_sync.py`, `docs/BASE_DE_DATOS_SQLITE.md`,
  `docs/PLAN_CORRECCION_FLUJO.md`, `docs/PLAN_IMPLEMENTACION_PASO_A_PASO.md`,
  `docs/PLAN_PROGRESO.md`, `repomix-output.xml`, `repomix.config.json`,
  `test/test_ledger_cache.py`).

El usuario decide cuándo commitear cada grupo; esta sesión nunca usó `git add -A`/`git add .`,
solo rutas explícitas de archivos nuevos o ya limpios.
