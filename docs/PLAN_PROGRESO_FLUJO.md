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
`prematch_steps.py`, `tools/ledger_cli.py`, `CLAUDE.md`) ya estaban sucios antes de empezar. La
regla 10 pide no incluirlos en mis commits, pero `git add <ruta>` sobre un archivo que ya tiene
cambios ajenos añadiría también esos cambios ajenos al commit. Decisión adoptada (anotada aquí en
vez de forzar la regla, por la regla 13): para cada paso que deba tocar uno de estos archivos,
antes de editar hago `git stash push -- <rutas>` (aísla el contenido ajeno dejando el archivo en
su versión de HEAD), edito sobre esa base limpia, `git add` + `git commit` solo de mi cambio, y
después `git stash pop` para reintegrar el contenido ajeno sobre mi commit. Si el pop genera
conflicto se resuelve a mano conservando ambos cambios y se anota aquí. Los archivos nuevos
(`bet_engine/ledger/sync.py`, etc.) no tienen este problema: son contenido ajeno no commiteado
que edito in-place y NO incluyo en mis commits (regla 10), dejando constancia de qué añadí.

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

Commit de este paso: ver tabla final.
