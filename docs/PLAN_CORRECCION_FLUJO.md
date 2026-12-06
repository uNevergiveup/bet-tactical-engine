# PLAN_CORRECCION_FLUJO — Estabilizar el flujo `hour_batches` y hacerlo aprovechable

Destinatario: Claude Code, modo AUTÓNOMO. Rama: la actual (`refactor/etapa2-fundamentos`). No crear ramas, no hacer push.
Contexto: los lotes del 3-dic-2026 (17:00 y 19:00) terminaron con 0 prefinalistas. El análisis mostró que el motor es correcto pero (a) 83% de las opciones vienen de familias sin calibración, (b) 46% no tienen devig, (c) el margen de LIMITADA es casi inalcanzable, (d) el ledger solo registra lo que llega a cierre (10 observaciones), así que el sistema no puede aprender, y (e) el LLM está colocado como selector de prefinalistas, duplicando al motor.
Objetivo: que el motor decida y registre TODO, que el LLM quede como investigación estructurada + veto monótono, y que el ledger acumule evidencia para recalibrar con datos.

---

## A. Reglas de operación (obligatorias)

1. Trabaja solo en la rama actual. Nada de `git push`, `git checkout -b`, `git reset --hard`, `git stash`, `git clean`.
2. Divide tú mismo el trabajo en los pasos C. Ejecútalos en orden. Un paso = uno o más commits pequeños.
3. Al empezar y tras cada paso, actualiza `docs/PLAN_PROGRESO_FLUJO.md` con: `PASO N — título — ESTADO: COMPLETO | OMITIDO | BLOQUEADO`, archivos tocados, resultado de la verificación, hash del commit y, si aplica, la pregunta pendiente para el usuario.
4. Si un paso falla la verificación, intenta corregirlo como máximo 2 veces. Si sigue fallando: revierte SOLO tus cambios de ese paso (`git checkout -- <archivos tuyos>` o `git revert`), márcalo `BLOQUEADO` con el motivo y continúa con el siguiente paso que no dependa de él.
5. Tests: usa el mismo runner equivalente que usaste antes (descubre en `test/`). Línea base conocida: 1284 tests / 23 failures / 55 errors / 82 skipped. Ningún paso puede aumentar fallos o errores respecto a la línea base. Cada función nueva lleva su test en `test/`.
6. Sin red. No ejecutes scraper, Playwright, API-Football, ni `hour-batch-prepare/refresh` reales. No leas `.env`. Verifica con tests, con datos ya existentes en `outputs/` (solo lectura) y con la copia de ledger (ver regla 8).
7. NO cambies: umbrales (`calibration_accreditation.py`, `staking_and_policy.py` constantes), `distributions.py`, ni nada que invalide los `code_hashes` de `config/calibration/*.json`. Los cambios de umbral van como pregunta pendiente (Paso 8), no se aplican.
8. El ledger real es `outputs/ledger/ledger.sqlite`. Antes de cualquier prueba que escriba, copia a `/tmp/ledger_prueba.sqlite` y prueba ahí. Las migraciones de esquema deben ser aditivas (solo `ADD COLUMN`/tablas nuevas, con valores por defecto), idempotentes y compatibles hacia atrás.
9. Todo hook nuevo dentro de `prematch_hour_batch.py`/`prematch_steps.py` va envuelto en `try/except Exception` que registra una advertencia y NUNCA aborta `prepare`, `refresh` ni `settle`.
10. Archivos con cambios previos sin commitear (`git status --short` al inicio; guarda la lista como PREEXISTENTE_SUCIO en el progreso): puedes editarlos si el paso lo exige, pero NO los incluyas en tus commits; deja constancia en el progreso. Haz `git add` solo de rutas explícitas, nunca `git add -A` ni `git add .`.
11. Funciones idempotentes: correrlas dos veces no duplica filas ni cambia resultados.
12. Documentación y mensajes en español. Mensajes de commit: `tipo(ámbito): resumen` (ej. `feat(devig): partición RESULT_AND_GOALS`).
13. No inventes datos. Si un hecho de la sección B no se cumple en el repo, anótalo en el progreso y adapta el paso en lugar de forzarlo.

---

## B. Hechos verificados (revísalos en el Paso 0)

- Lote 19:00 de ejemplo: `outputs/discovery/2026-12-03_1500_0300_fase1_20261203T133840808101Z/hour_batches/2026-12-03_1900/packets/81eb0528fd9f4c62b73fbb0138fe3838/` (también el de 17:00: `.../2026-12-03_1700/packets/db4afcf6ac0241bcbb70ad98531eb37c/`). Contienen `lote.json`, `lote_evidencia.json`, `prefinalistas_quant_auto.json`, `events/<EVENT_ID>/catalogo.json`.
- `lote.json → fixtures[] → priced_and_linked_options[]`: campos `selection_id, market_family, canonical_key, market_header_literal, selection_literal, line, odd (string), settlement_status, model_evidence{raw_n,effective_n,...}, quant_policy{status, bet_authorized, p_model_raw, p_model, p_market_fair, market_overround, ev_model, ev_conservative_low, raw_sample_n, effective_sample_n, calibration_level, blocking_reasons, leak_guard_blocked, correlation_axis}`. Los fixtures del lote NO traen `league_id` en el nivel superior (solo `football_context.competition`), pero la tabla `fixtures` del ledger sí lo tiene (2328/2328 filas con `league_id`).
- `compute_market_devig_map` (`bet_engine/markets/staking_and_policy.py` ~línea 104) solo agrupa pares/tríos: 1X2, 1X2 H1, BTTS, DNB, pares O/U y AH (`_OU_PAIR_RE`, `_AH_PAIR_RE`). Llamadores: `prematch_hour_batch.py` (líneas ~189 y ~1478) y `bet_engine/markets/bwin_evaluator.py` (~441).
- Patrones de `canonical_key` reales:
  - `result_and_goals_{home_win|draw|away_win}_{over|under}_{E}_{D}` (ej. `result_and_goals_draw_over_2_5`). Para cada línea `E_D` hay 6 selecciones que forman una partición del resultado; en los 2 lotes hay 56 grupos completos (336 opciones ganarían `p_market_fair`).
  - `double_chance_1x`, `double_chance_12`, `double_chance_x2`: 14 tríos completos (42 opciones).
  - `eh_m{N}_{home|away}` y `eh_p{N}_{home|away}` (hándicap europeo). La selección "empate" de cada hándicap NO está identificada aún: averiguarla en Paso 1.
  - Multigol: `home_multigoal_{a}_{b}`, `home_multigoal_5_plus`, `away_...` (NO forman partición única; no hacer devig).
- `ledger`: `bwin_quotes` ya contiene 189 877 cuotas (sin p_model). `observations` solo 10 filas (únicamente vienen de `ingest_cierre`). Columnas de `observations`: `fixture_id, selection_id, league_id, kickoff_utc, market_family, canonical_key, odd_open, odd_last, p_model_raw, p_model_eff, p_market_fair_open, p_market_fair_last, p_shadow_local_bias, ev_model, evaluation_lane, bet_authorized, stake_pct, llm_decision, llm_stake_pct, llm_ratifies, result, settlement_status, settled_utc`.
- `bet_engine/markets/goal_grid_settlement.py`: `settle_goal_grid_selection(market_family, canonical_key, *, hg, ag) -> bool | "PUSH" | "NOT_SUPPORTED"`. Familias soportadas: GOALS_FT, GOALS_TEAM, MATCH_RESULT_1X2, DOUBLE_CHANCE, BTTS, DRAW_NO_BET, MULTIGOAL_TEAM, RESULT_AND_GOALS. `EUROPEAN_HANDICAP_1X2` y `HANDICAP_1_2` devuelven NOT_SUPPORTED.
- `prematch_hour_batch.py::_build_auto_quant_shortlist(packet)` (~línea 584) arma `prefinalistas_quant_auto.json` solo con opciones `bet_authorized` (o props candidatos), ev ≥ 5%, máx. 2 por partido y 3 prefinalistas (+reservas, `MAX_PREFINALISTS`).
- `bet_engine/context/cierre_decision_schema.py` ya aplica la regla monótona (el LLM solo puede vetar o reducir stake respecto a `execution_ticket.allocations`).
- Con los datos del 3-dic, solo 4 opciones cumplían "EV ≥ 5%, EV conservador > 0, cuota ≤ 4.2, n ≥ 8" sin estar autorizadas; todas con bloqueos duros (divergencia extrema o divergencia no verificable). Es decir: el Nivel B no producirá apuestas, solo observaciones. Eso es correcto.

---

## C. Pasos

### PASO 0 — Línea base y verificaciones
1. `git status --short`, `git log -5 --oneline`; guarda la lista PREEXISTENTE_SUCIO.
2. Corre la suite con tu runner equivalente y compara con la línea base de la regla 5.
3. Crea `docs/PLAN_PROGRESO_FLUJO.md`.
4. Verifica y anota en el progreso (sin cambiar código):
   - (a) Cómo `sync._fixture_row_from_dict` obtiene `league_id` para la tabla `fixtures` y si `league_id` está disponible para todos los fixtures de un `lote.json` (cruza `fixture_id` del lote con la tabla `fixtures`).
   - (b) Clave única de `observations` y comportamiento de `store.upsert_observation` (¿conflicto por `(fixture_id, selection_id)`? ¿sobrescribe?).
   - (c) De dónde sale el marcador final que usa `hour-batch-settle` (busca en `prematch_steps.py`/`prematch_hour_batch.py` la generación de `liquidacion.json`) y qué columnas ofrecen `api_fixture_stats`/`fixtures` para marcador final.
   - (d) Cómo `_read_shortlist` (`prematch_hour_batch.py` ~línea 802) y los comandos `hour-batch-research/refresh` eligen entre `prefinalistas.json` y `prefinalistas_quant_auto.json`.
   - (e) Lista de valores distintos de `blocking_reasons` en los dos lotes del 3-dic, con conteo. Guárdala: se usa en el Paso 4.
5. Criterio: progreso creado y 5 verificaciones respondidas. Sin commit de código.

### PASO 1 — Devig multivía (RESULT_AND_GOALS, DOUBLE_CHANCE y, si se puede, hándicap europeo)
Archivo principal: `bet_engine/markets/staking_and_policy.py::compute_market_devig_map`.
1. Revisa el formato de salida actual del mapa (`p_fair`, `overround`, grupo, etc.) y respétalo exactamente para que `bwin_evaluator` y `prematch_hour_batch` lo consuman sin cambios.
2. RESULT_AND_GOALS: por cada línea `E_D`, si existen las 6 claves (`home_win|draw|away_win` × `over|under`), normaliza proporcionalmente (`p_i = (1/odd_i) / Σ(1/odd_j)`), con `overround = Σ(1/odd_j) − 1`. Grupo incompleto → no registrar nada (nunca devig parcial).
3. DOUBLE_CHANCE: si existen `double_chance_1x`, `_12`, `_x2`, las tres probabilidades suman 2: `p_i = (1/odd_i) / (Σ(1/odd_j) / 2)`, `overround = Σ(1/odd_j)/2 − 1`.
4. EUROPEAN_HANDICAP_1X2: en `events/*/catalogo.json` de los dos lotes, localiza para un mismo hándicap las tres selecciones (local, empate, visitante) y su `canonical_key`. Si el trío es inequívoco, implementa el devig 3-way por hándicap. Si no es inequívoco, deja esa familia sin devig, anótalo en el progreso y sigue (el paso sigue COMPLETO con lo demás).
5. MULTIGOAL_TEAM: no tocar.
6. Aplica el tope existente `MAX_ACCEPTABLE_OVERROUND` igual que en los grupos actuales (no cambiar la constante).
7. Tests (`test/test_devig_multiway.py`): trío DC con `p` conocidas, grupo RAG de 6 con suma 1, grupo incompleto → sin entrada, regresión de 1X2/BTTS/O-U inalterada.
8. Verificación con datos reales (solo lectura): carga `events/*/catalogo.json` de los dos lotes, construye el mapa `odds` por `canonical_key` y reporta cuántas opciones RAG/DC ganan `p_market_fair` (esperado ≈ 336 y ≈ 42) y la distribución de overrounds. Pégalo en el progreso.
9. Criterio: tests nuevos OK, sin regresiones. Commit.

### PASO 2 — Ledger: registrar TODAS las opciones del lote como observaciones "paper"
Archivos: `bet_engine/ledger/store.py`, `bet_engine/ledger/sync.py`, `tools/ledger_cli.py`, `prematch_hour_batch.py` (hook), test nuevo.
1. Migración aditiva (esquema 1.5): columnas nuevas en `observations`: `tier TEXT` (A/B/C), `source_stage TEXT` ('prepare'|'cierre'), `blocking_reasons TEXT` (JSON), `raw_sample_n REAL`, `effective_sample_n REAL`, `calibration_level TEXT`, `packet_id TEXT`. Usa el mecanismo de migración que ya exista en `store.py` (si no hay, `PRAGMA table_info` + `ALTER TABLE ADD COLUMN`).
2. `sync.ingest_lote_observations(packet, db_path) -> dict` (contadores `inserted/updated/skipped`): para cada opción de cada fixture del lote, escribe/actualiza una fila con `odd_open` = cuota del lote, `p_model_raw`, `p_model_eff` (= `p_model`), `p_market_fair_open`, `ev_model`, `evaluation_lane`, `bet_authorized`, campos de muestra y bloqueos. `league_id` y `kickoff_utc` salen de lo verificado en Paso 0(a) (preferir cruce con tabla `fixtures`; si falta, dejar NULL y contar).
3. Regla de no pisar: si ya existe una fila con `source_stage='cierre'` para ese `(fixture_id, selection_id)`, NO sobrescribas sus campos de cierre (stake, llm_*, odd_last, p_market_fair_last); solo rellena campos que estén NULL.
4. Comando CLI `ledger_cli.py ingest-lote-observations --lote-json <ruta> [--db ...]` y llamada desde `ingest-run`/`ingest-all` cuando recorre `lote.json`.
5. Hook en `prepare()` (justo después de escribir `lote.json`/`prefinalistas_quant_auto.json`), respetando la regla 9. Reutiliza el patrón de `_ledger_sync_prepare`.
6. Tests: lote sintético con 3 opciones (una autorizada, una bloqueada, una sin devig) → 3 filas; segunda ejecución → 0 inserciones nuevas; fila de cierre preexistente no se pisa.
7. Verificación real: copia el ledger a `/tmp/ledger_prueba.sqlite`, ingiere los dos `lote.json` del 3-dic y reporta conteos (esperado ≈ 1 438 filas, `tier` aún NULL) y filas con `league_id` NULL.
8. Criterio: tests OK, ingesta idempotente. Commit.

### PASO 3 — Liquidación paper de observaciones
Archivos: `bet_engine/ledger/sync.py` (o módulo nuevo `bet_engine/ledger/paper_settlement.py`), `tools/ledger_cli.py`, test.
1. `settle_paper_observations(db_path, *, now_utc=None, min_hours_after_kickoff=3) -> dict`: selecciona observaciones con `result IS NULL`, `settlement_status` no terminal y `kickoff_utc + min_hours` pasado; obtiene el marcador final de la fuente identificada en Paso 0(c) (solo datos locales ya en el ledger/outputs; sin red); llama a `settle_goal_grid_selection(market_family, canonical_key, hg=, ag=)`.
2. Mapeo: `True→result=1`, `False→0`, `PUSH→` el mismo tratamiento que ya usa `_map_outcome` en `sync.py` (reutilízalo, no lo dupliques), `NOT_SUPPORTED→` deja `result NULL` y `settlement_status='NOT_SUPPORTED'`.
3. Si no hay marcador disponible para el fixture, no tocar la fila (contador `sin_marcador`).
4. CLI: `ledger_cli.py settle-paper [--db] [--now-utc]`. Llamarlo también desde `hour-batch-settle` con la regla 9.
5. Tests: marcador 2-1 → `over_2_5_goals`=1, `btts_yes`=1, `result_and_goals_home_win_over_2_5`=1, `double_chance_x2`=0; familia no soportada → NOT_SUPPORTED; idempotencia.
6. Criterio: tests OK. Commit.

### PASO 4 — Nivel B exploratorio (stake 0) generado por regla, solo para registro
Archivos: `prematch_hour_batch.py` (nueva función junto a `_build_auto_quant_shortlist`), test.
1. Define en un único lugar (constante nombrada) la lista `SOFT_BLOCKS` con los motivos de bloqueo "blandos" a partir del inventario del Paso 0(e) (típicamente calibración no acreditada/limitada, margen conservador insuficiente). Los bloqueos duros (`leak_guard_blocked`, divergencia extrema, divergencia no verificable, muestra insuficiente, liquidación no verificada) NUNCA son blandos.
2. `_build_exploratory_tier(packet)`: opciones con `bet_authorized=False`, sin bloqueos duros, `ev_model ≥ 0.05`, `ev_conservative_low > 0`, cuota ≤ 4.2 y `min(raw_n, eff_n) ≥ 8`; máximo 3 por lote, 1 por `(fixture_id, correlation_axis)`. Salida: `exploratorios_paper.json` en la carpeta del paquete (`{"packet_id":..., "tier":"B", "stake_pct":0.0, "candidates":[...]}`). No se envía a research/refresh/cierre y no genera stake.
3. Asigna `tier` en las observaciones del Paso 2: `A` = `bet_authorized`, `B` = seleccionada por esta función, `C` = resto. Actualiza `ingest_lote_observations` para recibir esa asignación.
4. Test: lote sintético con casos de cada tipo; el resultado es determinista (mismo input, mismo output).
5. Verificación real con los dos lotes del 3-dic: reporta qué quedaría en B (esperable: 0–4 y probablemente vacío por bloqueos duros; está bien).
6. Criterio: tests OK. Commit.

### PASO 5 — El motor es el selector por defecto; el LLM de fase 1 solo puede filtrar

> **Revisado 2026-12-04:** el punto 1(b) se sustituye. Si `prefinalistas.json` tiene candidatos, el LLM
> puede elegir cualquier `selection_id` del bloque (`priced_and_linked_options` de fixtures REVISABLE).
> Los que no estén en el auto-shortlist entran con `exploratory: true` y `exploratory_reason`
> (por defecto `FUERA_DEL_SHORTLIST_DEL_MOTOR`). Motivo: el shortlist del motor quedaba sesgado hacia props
> (filtro más permisivo que el de colectivos) y el LLM no podía proponer goles, córners o hándicap con
> tesis propia. El stake sigue saliendo del `execution_ticket` del refresh y el cierre solo veta o reduce.
Archivos: `prematch_hour_batch.py` (`_read_shortlist` y comandos relacionados), documentación del encargo, tests.
1. Con lo averiguado en Paso 0(d), diseña el menor cambio posible tal que: (a) si NO existe `prefinalistas.json` o está vacío pero `prefinalistas_quant_auto.json` tiene candidatos, `hour-batch-research` y `hour-batch-refresh` usan los del motor y lo dicen por consola; (b) si `prefinalistas.json` existe y tiene candidatos, solo se aceptan `selection_id` que estén en el auto-shortlist del motor (el LLM puede quitar o reordenar roles, no añadir). Un `selection_id` añadido por el LLM que no esté en el motor se descarta con advertencia explícita.
2. Si el cambio exige tocar más de ~80 líneas o rompe tests existentes de forma no trivial, déjalo `BLOQUEADO` con la propuesta en el progreso (el usuario decide).
3. Reduce el encargo `encargo_analista_codex_argon.md` cuando sea simple: en lugar de volcar todas las opciones, incluir (i) el inventario por familia (conteos), (ii) los candidatos del motor (Nivel A), (iii) hasta 10 casi-candidatos (Nivel B/C con mejor `ev_conservative_low` sin bloqueos duros) y (iv) la ruta a `lote_evidencia.json` para consulta puntual. Si esto complica el formato que esperan los tests, omite este subpunto y anótalo.
4. Tests: casos (a) y (b) con paquetes sintéticos; regresión del flujo con `prefinalistas.json` válido.
5. Criterio: tests OK. Commit.

### PASO 6 — Chequeo de plausibilidad con la tabla (solo anotación)
Archivos: módulo nuevo `bet_engine/markets/plausibility.py`, integración mínima en `ingest_lote_observations`, test. Si `football_context.standings` no tiene datos suficientes en los lotes reales, marca el paso `OMITIDO`.
1. Función pura `plausibility_flag(option, football_context) -> str | None`. Para familias 1X2, DOUBLE_CHANCE y hándicap: si el lado favorecido por `p_model_raw` tiene peor puntos-por-partido que el rival en ≥ 0.75 y ambos tienen ≥ 8 partidos jugados, devuelve `CONTRADICE_TABLA`; si no, `None`.
2. No bloquea nada ni cambia stakes. Solo guarda el flag en `blocking_reasons` de la observación bajo la clave `plausibility` (o en columna nueva `plausibility_flag` si es más limpio) para análisis posterior.
3. Test con tabla sintética. Criterio: tests OK. Commit.

### PASO 7 — Informe del ledger: ¿el modelo bate al mercado? ¿el LLM aporta?
Archivos: `bet_engine/ledger/metrics.py`, `tools/ledger_cli.py` (comando `report`), test.
1. Amplía `report` con filtros `--tier A|B|C`, `--since YYYY-MM-DD` y `--only-settled`.
2. Por `market_family` y total, usando solo observaciones liquidadas con `result` 0/1: n, Brier del modelo (`p_model_eff`), Brier del mercado limpio (`p_market_fair_open`), diferencia con IC bootstrap 95% (semilla fija), y ROI plano con stake 1 para Nivel A.
3. Sección "progreso hacia acreditación": por familia, n liquidadas frente a `LIMITED_MIN_AGGREGATE_OOS_N` (500) y por liga frente a `ACCREDITED_MIN_LEAGUE_OOS_N` (200); lee esas constantes del módulo, no las copies.
4. Sección "LLM": para observaciones con `llm_decision`, comparar resultados cuando `llm_ratifies=1` frente a `0` (veto) y ROI hipotético de "solo motor" frente a "motor + veto LLM". Si n < 30 por grupo, imprimir `INSUFICIENTE` en lugar de cifras.
5. Tests con ledger sintético. Criterio: tests OK, `report` funciona sobre la copia `/tmp/ledger_prueba.sqlite`. Commit.

### PASO 8 — Análisis reproducible de la ventana LIMITADA (sin cambiar umbrales)
Archivos: `tools/limitada_window.py`, `docs/REVISION_UMBRALES.md`, test pequeño.
1. Script que, leyendo las constantes reales (`LIMITED_MARKET_SHRINK_MODEL_WEIGHT`, `LIMITED_MAX_MODEL_MARKET_DIVERGENCE`, `LIMITED_MAX_STAKE_PCT`, `MAX_MODEL_MARKET_DIVERGENCE`, EV mínimo), tabula para cuotas de 1.5 a 4.2 el intervalo de `p_model_raw` que permite autorización y su ancho en puntos porcentuales. Esperado: imposible para cuota ≤ 2.0; ≈ 2.3 pp a 2.5; ≈ 3.9 pp a 3.0.
2. `docs/REVISION_UMBRALES.md`: tabla resultante, regla de decisión propuesta ("no relajar umbrales hasta tener ≥ 500 observaciones liquidadas del Nivel A+B con diferencia Brier modelo–mercado cuyo IC95 excluya 0"), y la lista de preguntas para el usuario: (1) ¿relajar la divergencia LIMITADA 0.12→0.15 en familias con devig verificable?; (2) ¿permitir stake LIMITADA en cuota ≤ 2.0?; (3) ¿acreditar familias por liga solo cuando el ledger alcance el n requerido?
3. NO modificar ninguna constante. Criterio: script corre y el doc existe. Commit.

### PASO 9 — Documentación
1. `docs/PREMATCH_STEPS_RUNBOOK.md`: actualizar el flujo (motor decide → research solo para Nivel A → refresh → cierre LLM con veto monótono → settle → ledger paper → informe). Solo añadir/editar secciones relacionadas; respeta la regla 10 si el archivo está sucio.
2. `docs/LEDGER_Y_CLV.md`: nuevos comandos `ingest-lote-observations`, `settle-paper`, `report --tier/--since`.
3. `CLAUDE.md` y `AGENTS.md`: SOLO añadir líneas (nada de reescribir): el LLM no selecciona prefinalistas; el motor es el selector; el Nivel B es solo registro.
4. Criterio: docs actualizados. Commit solo de los archivos permitidos por la regla 10.

### PASO 10 — Verificación final
1. Suite completa vs línea base (sin regresiones).
2. En la copia `/tmp/ledger_prueba.sqlite`: ingesta de los dos lotes del 3-dic → `settle-paper` (no habrá marcadores si no existen; documentarlo) → `report`. Pega el resultado.
3. Revisa `git status --short`: lista lo que quedó sin commitear y por qué.

---

## D. Fuera de alcance
- Cambiar umbrales de acreditación, EV mínimo, Kelly, exposición o `distributions.py` (Paso 8 solo propone).
- Automatizar la investigación con Gemini/Grok/Perplexity (decisión pendiente del Paso 10 del plan anterior).
- Generar artefactos de calibración nuevos o activar el factor de sesgo local.
- Recalibrar o tocar familias de props.
- Cualquier llamada de red o ejecución real de scraper/API.

## E. Entrega final
Al terminar escribe en `docs/PLAN_PROGRESO_FLUJO.md` y responde con:
1. Una tabla `PASO | ESTADO | commit | nota`.
2. Línea de tests: antes/después (tests, failures, errors).
3. Cifras reales de la verificación: opciones con nuevo `p_market_fair` (RAG/DC/EH), filas ingeridas en el ledger de prueba, candidatos de Nivel B.
4. Lista de preguntas pendientes para el usuario (Paso 5 si quedó bloqueado, Paso 8, EH sin devig).
5. Archivos con cambios sin commitear y el motivo.
