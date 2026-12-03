# PLAN DE IMPLEMENTACIÓN PASO A PASO — `bet-tactical-engine`

Origen: análisis del 2026-12-02 (`claude/analisis_bet_tactical_engine_2026-12-02.md` en el proyecto "bet-tactical").
Destinatario: un modelo de Claude Code básico. Por eso cada paso es pequeño, cita archivos y funciones reales y tiene un criterio de aceptación que se puede comprobar.

**Modo de uso: UN solo prompt de arranque.** El agente recorre los pasos 0 a 11 en orden, por sí mismo, dividiendo cada paso en tareas internas (ver reglas 1 a 3 de la sección A). **No se crea ninguna rama nueva**: todo se hace en la rama actual del repo.

---

## A. REGLAS GLOBALES (aplican a TODOS los pasos)

1. **Modo autónomo, un paso a la vez.** Recorre los pasos en orden (0, 1, 2, … 11). Trabaja **solo en el paso actual**: no adelantes trabajo de pasos posteriores ni mezcles cambios de dos pasos en un mismo commit. Cuando un paso cumple su criterio de aceptación y queda commiteado, pasa al siguiente **sin esperar al usuario**.
2. **Divide internamente.** Al empezar la sesión crea una lista de tareas (la herramienta de lista de tareas de Claude Code) con **una tarea por paso**. Al empezar cada paso, divídelo en subtareas, una por cada numeral (1., 2., 3. …) del paso, y márcalas en curso/completadas a medida que avanzas. La última subtarea de cada paso es siempre "comprobar el criterio de aceptación y commitear".
3. **Registro de progreso y reanudación.** Mantén el archivo `docs/PLAN_PROGRESO.md` (sin commitear, no lo añadas a git). Al terminar cada paso añade una línea con el formato de la sección E. **Al arrancar, lee ese archivo**: si existe, no repitas los pasos marcados COMPLETO y continúa en el primer paso no completado. Si tu contexto se llena, el usuario puede lanzar de nuevo el mismo prompt de arranque y retomarás desde ahí.
4. **Lee antes de editar.** Abre cada archivo que cita el paso con la herramienta de lectura. Si un nombre de función, clave o línea no coincide con lo que dice el plan, **aplica la regla 11 (paso BLOQUEADO)** y anota la discrepancia exacta. No improvises ni inventes nombres.
5. **Cambios mínimos.** Solo los archivos que nombra el paso. No renombres, no reformatees, no "limpies" código ajeno.
6. **Solo biblioteca estándar de Python.** No añadas dependencias ni toques `requirements.txt`.
7. **Prohibido** (ni siquiera para probar):
   - ejecutar `scraper_bwin.py`, `discover_fixtures.py`, `prematch_steps.py phase1-run` o cualquier comando con `--confirm-external`;
   - llamar a API-Football o a cualquier red;
   - leer, imprimir o editar `config/.env`;
   - tocar `config/competition_registry.json` (tiene cambios del usuario sin commitear);
   - escribir en `outputs/` desde los tests (el runner `tools/run_offline_tests.py` lo bloquea). En tests usa `tempfile`;
   - `git push`, `git reset --hard`, `git clean`, `git add -A`, `git add .`, `git commit -a`, `git stash`;
   - **crear o cambiar de rama** (`git branch`, `git switch`, `git checkout`): trabajas siempre en la rama que ya estaba activa al empezar.
8. **Git:** commits directamente en la rama actual. Un commit por paso, añadiendo solo los archivos del paso con `git add <ruta>` explícita (nunca los archivos ajenos modificados). Formato del mensaje: `feat(paso-N): <qué hace en una línea>`. El Paso 0 anota el hash de partida (`git rev-parse HEAD`) para que el usuario pueda volver a ese punto si quiere.
9. **Comando de tests de un módulo** (desde la raíz del repo):
   `PYTHONPATH=test:. .venv/bin/python -m unittest <nombre_modulo_sin_.py> -v`
   **Suite completa offline:** `.venv/bin/python -B tools/run_offline_tests.py`
10. **Estilo del repo:** comentarios y mensajes en español, `from __future__ import annotations`, type hints, funciones pequeñas y puras cuando se pueda, sin `print` dentro de módulos de librería (solo en `tools/*.py`).
11. **Cuándo un paso queda BLOQUEADO.** Marca el paso como BLOQUEADO (no lo commitees a medias) y sigue con los demás cuando ocurra cualquiera de estas cosas:
    - un test falla y no sabes por qué tras **2 intentos** (guarda el error completo en `docs/PLAN_PROGRESO.md`; no borres ni debilites tests para que pasen);
    - un nombre de función, clave o ruta del plan no coincide con el código real y arreglarlo exigiría inventar;
    - el criterio de aceptación no se cumple;
    - el paso exige una decisión del usuario. **No preguntes ni esperes**: no decidas por él, deja el paso BLOQUEADO con la pregunta anotada.
    Antes de marcar BLOQUEADO deshaz los cambios a medias de ese paso, solo de los archivos que tú tocaste en él (restaura con `git restore <archivo>` los que ya existían y elimina los nuevos que creaste), para dejar el árbol limpio.
12. **Dependencias entre pasos.** Si un paso queda BLOQUEADO, marca como OMITIDO los que dependen de él y continúa con el resto:
    - Paso 4 depende del 3 · Paso 5 depende del 4 · Paso 6 depende del 3 y del 5 · Paso 9 depende del 3 · Paso 11 depende de 1, 2 y 6.
    - Los pasos 1, 2, 3, 7 y 8 son independientes entre sí.
13. **Al terminar el Paso 11 (o cuando no quede ningún paso ejecutable)** escribe el REPORTE FINAL de la sección E y detente.

---

## B. DATOS DEL REPO QUE YA SE VERIFICARON (no los vuelvas a descubrir)

- Raíz: `~/Projects/bet-tactical-engine`. Python: `.venv/bin/python`. Tests en `test/`.
- Rama activa al preparar el plan: `refactor/etapa2-fundamentos` (es donde se trabaja; no se crea otra). Hay `config/competition_registry.json` modificado y `.claude/` sin seguimiento: **no son tuyos**, no los añadas a ningún commit.
- `cierre.json` (en `outputs/discovery/<RUN>/hour_batches/<HORA>/packets/<PACKET>/refresh/<REFRESH>/cierre.json`) tiene:
  - claves raíz: `evaluated_at_utc`, `bankroll_reference`, `fixtures` (lista);
  - cada `fixtures[i]`: `fixture_id`, `bwin_event_id`, `league_id`, `kickoff_utc`, `comparisons` (lista), `execution_ticket`;
  - cada `comparisons[j]`: `selection_id`, `market_family`, `canonical_key`, `market_header_literal`, `selection_literal`, `odd` (**es un string**, p. ej. `"2.35"`), `quant_decision`, `shadow_evaluation`;
  - `quant_decision`: `bet_authorized`, `evaluation_lane` (`QUANT_CALIBRATED` o `TACTICAL_PROP_LLM_GATED`), `p_model`, `p_model_raw` (solo colectivos), `p_market_fair` (solo colectivos), `ev_model`, `raw_kelly_stake_pct`, `blocking_reasons`;
  - `execution_ticket.allocations[k]`: `selection_id`, `decision` (`"BET"`), `evaluation_lane`, `stake_pct_bank`, `odd` (float).
  - Los `cierre.json` antiguos tienen un esquema más pobre: **usa siempre `.get()`** y salta lo que no tenga `selection_id`.
- `bet_engine/context/cierre_decision_schema.py`: `validate_decision_block`, `validate_cierre_llm_markdown(markdown_text, *, offered_selection_ids=None)`, constantes `DECISION_VALUES`, `ZERO_STAKE_DECISIONS`, `MAX_STAKE_PCT = 2.00`. Devuelve `{"status": "OK"|"INVALIDO_FORMATO", "reason", "decision_block"}`.
- Quien llama a `validate_cierre_llm_markdown`: `prematch_steps.py` (función del comando `check-cierre-decision`, hacia la línea 2183) y `prematch_hour_batch.py` (función de `hour-batch-settle`, hacia la línea 1987).
- `bet_engine/markets/staking_and_policy.py`: `MAX_SINGLE_STAKE_PCT = 2.00`, `MIN_SINGLE_STAKE_PCT = 0.50`, `evaluate_player_prop_quant` (hacia la línea 202; el tope de stake de props está hacia la línea 357: `prop_max_stake = MAX_SINGLE_STAKE_PCT if settlement_verified else min(MAX_SINGLE_STAKE_PCT, 0.75)`), `evaluate_collective_quant_policy`, `compute_kelly_stake_pct`, `compute_market_devig_map` (devig **proporcional**).
- `bet_engine/modeling/distributions.py`: `dixon_coles_joint_grid(lam_home, lam_away, rho=-0.05, max_goals=12)`, `MODEL_VERSION`. **No se modifica sin permiso explícito del usuario** (cambiarlo invalida el hash del artefacto de calibración).
- `bet_engine/modeling/calibration.py` exporta `brier_score(pairs)`, `log_loss(pairs)`, `expected_calibration_error(pairs)` con `pairs = [(p, y), ...]`.
- `audit/iteracion_2_1a/PREDICCIONES_OOS.csv`: 6969 filas; columnas útiles `kickoff_utc, stratum, window, in_split_2248_test, hg, ag, lambda_home, lambda_away, p_home, p_draw, p_away, p_over_2_5, actual_1x2, actual_o25, brier_o25`. El subconjunto del artefacto es `window == "L20"` y `in_split_2248_test == "True"` y `stratum != "NATIONAL_TEAM"` → **n = 2197**, Brier over 2.5 = **0.236105**, tasa observada over 2.5 = 0.5894, predicción media = 0.553.
- `tools/generate_calibration_artifact.py` genera `config/calibration/goals_ft_domestic_league.json`. Comando: `PYTHONPATH=. .venv/bin/python tools/generate_calibration_artifact.py`.
- `bet_engine/markets/goal_grid_settlement.py`: `settle_selection_record(comparison, hg=, ag=, allocation=)`. `hour-batch-settle` escribe `liquidacion.json` (esquema `1.1-hour-batch-settlement`, claves `fixture_id`, `final_score`, `llm_decision`, `selections`). **Todavía no existe ningún `liquidacion.json` real.**

---

## C. LOS PASOS

### PASO 0 — Preparación y línea base (sin cambios de código)

Objetivo: anotar el punto de partida y la foto del estado de los tests antes de tocar nada. **No se crea ninguna rama.**

1. `git status --short`, `git branch --show-current` y `git rev-parse HEAD`. Anota la rama actual, el hash de partida y los archivos modificados que no son tuyos.
2. Si no existe `docs/PLAN_PROGRESO.md`, créalo (sin commitear) con una cabecera que incluya la rama, el hash de partida y la fecha. Si ya existe, es una reanudación: léelo y salta al primer paso no completado.
3. Ejecuta la suite completa: `.venv/bin/python -B tools/run_offline_tests.py > /tmp/baseline_tests.txt 2>&1` y quédate con el JSON final (tests, failures, errors, skipped). Si tarda más de 3 minutos, ejecútala en segundo plano y espera. Guarda esos números en `docs/PLAN_PROGRESO.md`.
4. **No hagas commit en este paso** (no hay cambios que commitear; el plan y el archivo de progreso quedan sin seguimiento).

Aceptación: el hash de partida y la línea base de tests están anotados en `docs/PLAN_PROGRESO.md` y no se modificó ningún archivo del repo salvo ese.

---

### PASO 1 — El LLM solo puede vetar o reducir stake (regla de monotonía)

Problema: hoy `validate_decision_block` solo exige `stake_pct <= 2.00` y que `selection_id` esté entre los ofrecidos. Un LLM puede declarar más stake que el cuantitativo o elegir una selección que Python no autorizó.

Archivos: `bet_engine/context/cierre_decision_schema.py`, `prematch_steps.py`, `prematch_hour_batch.py`, test nuevo `test/test_cierre_decision_monotonic.py`.

1. En `cierre_decision_schema.py` añade la función:
   `check_monotonic_against_quant(block: dict, allocations: list[dict]) -> tuple[bool, str | None]`
   - `block` es el bloque ya normalizado (salida de `validate_decision_block`).
   - Construye `alloc_by_id = {a["selection_id"]: a for a in allocations if a.get("decision") == "BET"}`.
   - Si `block["decision"]` está en `ZERO_STAKE_DECISIONS` → devuelve `(True, None)` (vetar siempre se permite).
   - Si `block["selection_id"]` no está en `alloc_by_id` → `(False, "LLM_ESCALA_SELECCION_NO_AUTORIZADA(<selection_id>)")`.
   - Si `block["stake_pct"] > float(alloc["stake_pct_bank"]) + 1e-9` → `(False, "LLM_STAKE_SUPERA_CUANTITATIVO(llm=<x>,quant=<y>)")`.
   - Coherencia de carril: `PICK` exige `alloc["evaluation_lane"] == "QUANT_CALIBRATED"`; `PICK_TACTICO_PROP` exige `"TACTICAL_PROP_LLM_GATED"`. Si no → `(False, "LLM_DECISION_CARRIL_INCOHERENTE")`.
   - Si `allocations` es `None` no se llama a esta función.
2. Extiende `validate_cierre_llm_markdown` con un parámetro opcional `allocations: list[dict] | None = None`. Si es `None` el comportamiento es **idéntico al actual**. Si no es `None` y el bloque es válido, llama a `check_monotonic_against_quant`; si falla, devuelve `{"status": "INVALIDO_FORMATO", "reason": <motivo>, "decision_block": None}` (mismo `status`, para no romper a quienes lo llaman).
3. En `prematch_steps.py`, en la función que ejecuta `check-cierre-decision` (busca `validate_cierre_llm_markdown(`), pasa `allocations=(row.get("execution_ticket") or {}).get("allocations") or []` cuando `args.cierre_json` está presente. Sin `--cierre-json` no pases nada.
4. En `prematch_hour_batch.py`, en la función de `hour-batch-settle` (busca `llm_decision = validate_cierre_llm_markdown(`), pasa `allocations=allocations` (la variable ya existe unas líneas antes).
5. Crea `test/test_cierre_decision_monotonic.py` (usa `unittest`, sin red, sin tocar `outputs/`) con estos casos:
   - NO_BET con cualquier allocations → OK.
   - PICK sobre selección no autorizada → rechazado con `LLM_ESCALA_SELECCION_NO_AUTORIZADA`.
   - PICK con stake mayor al cuantitativo → rechazado con `LLM_STAKE_SUPERA_CUANTITATIVO`.
   - PICK con stake igual → OK. Con stake menor → OK.
   - PICK sobre una allocation de carril `TACTICAL_PROP_LLM_GATED` → rechazado por carril.
   - `allocations=None` → mismo resultado que antes (compatibilidad).
6. Ejecuta tu test nuevo y los que ya cubren este módulo: `grep -l cierre_decision_schema test/*.py` y córrelos todos.

Aceptación: tests nuevos en verde; los existentes que importan el módulo siguen igual; `python prematch_steps.py check-cierre-decision --help` sigue funcionando.
Commit: `feat(paso-1): regla de monotonía del LLM frente a la asignación cuantitativa`.

---

### PASO 2 — Tope de stake de props alineado con la documentación y props en modo exploratorio

Problema: `CLAUDE.md` dice "stake máximo 0.75 %", pero el código permite hasta 2.00 % si la liquidación está verificada. Además el Carril 2 aprueba sin modelo propio ni liquidación verificada.

Archivo: `bet_engine/markets/staking_and_policy.py` (+ tests existentes que prueben props).

1. Cerca de `MAX_SINGLE_STAKE_PCT` añade:
   ```
   PROP_MAX_STAKE_PCT: float = 0.75
   # Política provisional: sin validación prospectiva, los props de jugador no se autorizan.
   PROPS_EXPLORATORY_ONLY: bool = True
   ```
2. En `evaluate_player_prop_quant` (lee la función completa, de `def evaluate_player_prop_quant` hasta el `return`), reemplaza la línea de `prop_max_stake` por `prop_max_stake = PROP_MAX_STAKE_PCT`.
3. En la misma función, justo antes de calcular `authorized`, si `PROPS_EXPLORATORY_ONLY` es `True` añade a la lista `blocks` el texto `"PROPS_SOLO_EXPLORATORIO_SIN_VALIDACION_PROSPECTIVA"`. El código existente ya pone `authorized = False` y `raw_kelly_stake_pct = 0.0` cuando hay bloqueos; **comprueba leyendo el código que es así** y, si no, repórtalo en lugar de inventar.
4. Busca los tests que esperan `BET_PROP_TITULAR_AUTORIZADO`: `grep -rln "BET_PROP_TITULAR_AUTORIZADO" test/`. En cada uno, envuelve las pruebas afectadas con `unittest.mock.patch.object(staking_and_policy, "PROPS_EXPLORATORY_ONLY", False)`. **No cambies ninguna otra aserción.**
5. Añade un test nuevo que verifique: (a) con el flag en `True` un prop que antes se autorizaba queda con `bet_authorized == False`; (b) con el flag en `False` el stake nunca supera `0.75` aunque `settlement_verified=True`.

Aceptación: tests nuevos y modificados en verde; el número de fallos de la suite completa no aumenta respecto al Paso 0.
Nota para el reporte final: poner `PROPS_EXPLORATORY_ONLY = False` reactiva los props (con tope 0.75 %).
Commit: `feat(paso-2): tope 0.75% en props y modo exploratorio por defecto`.

---

### PASO 3 — Ledger SQLite (solo el módulo y sus tests)

Objetivo: una tabla única con TODAS las selecciones analizadas (no solo las apostadas), para medir contra el mercado.

Archivos nuevos: `bet_engine/ledger/__init__.py` (vacío) y `bet_engine/ledger/store.py`; test `test/test_ledger_store.py`.

1. `store.py` con `sqlite3` de la biblioteca estándar. Constante `SCHEMA_VERSION = "1.0-ledger"`. Función `default_db_path() -> Path` que devuelve `<raíz del repo>/outputs/ledger/ledger.sqlite` (la raíz se calcula con `Path(__file__).resolve().parents[2]`). **Ninguna otra función usa esa ruta por defecto**: todas reciben `db_path` explícito.
2. Tabla `observations`, con `UNIQUE(fixture_id, selection_id)`:
   `id INTEGER PRIMARY KEY AUTOINCREMENT, fixture_id INTEGER NOT NULL, selection_id TEXT NOT NULL, bwin_event_id TEXT, league_id INTEGER, kickoff_utc TEXT, market_family TEXT, canonical_key TEXT, market_header_literal TEXT, selection_literal TEXT, odd_open REAL, odd_open_utc TEXT, odd_last REAL, odd_last_utc TEXT, p_model_raw REAL, p_model_eff REAL, p_market_fair_open REAL, p_market_fair_last REAL, ev_model REAL, evaluation_lane TEXT, bet_authorized INTEGER, stake_pct REAL, llm_decision TEXT, llm_stake_pct REAL, llm_ratifies INTEGER, source_cierre_sha256 TEXT, result INTEGER, settlement_status TEXT, settled_utc TEXT`
   y una tabla `meta(key TEXT PRIMARY KEY, value TEXT)` con `schema_version`.
3. Funciones:
   - `init_db(db_path)` crea carpeta padre, tablas y `meta`; es idempotente.
   - `upsert_observation(db_path, row: dict) -> str` devuelve `"inserted"` o `"updated"`. Al **insertar** guarda `odd_open`, `odd_open_utc` y `p_market_fair_open` con los valores recibidos. Al **actualizar** NO toca `odd_open*` ni `p_market_fair_open`; solo actualiza `odd_last`, `odd_last_utc`, `p_market_fair_last`, `p_model_raw`, `p_model_eff`, `ev_model`, `evaluation_lane`, `bet_authorized`, `stake_pct`, `source_cierre_sha256`. En la inserción, `odd_last = odd_open`.
   - `set_result(db_path, fixture_id, selection_id, *, result, settlement_status, settled_utc, llm_decision=None, llm_stake_pct=None, llm_ratifies=None)`. `result` es `1` (gana), `0` (pierde) o `None` (void o no soportada).
   - `fetch_rows(db_path, where_sql="", params=())` devuelve `list[dict]` (usa `sqlite3.Row`). Solo para lecturas; `where_sql` lo construye el código propio, nunca texto externo.
4. Todas las consultas con parámetros `?` (nunca f-strings con valores).
5. `test/test_ledger_store.py` con `tempfile.TemporaryDirectory`: inserta, actualiza (comprueba que `odd_open` NO cambia y `odd_last` sí), `set_result`, `init_db` dos veces sin error, restricción única.

Aceptación: tests en verde; `git status` no muestra ningún archivo nuevo bajo `outputs/`.
Commit: `feat(paso-3): módulo ledger SQLite`.

---

### PASO 4 — Herramienta de ingesta desde `cierre.json`

Archivo nuevo: `tools/ledger_cli.py` (script independiente; **no modifiques `prematch_steps.py`**). Test: `test/test_ledger_cli.py`.

1. `argparse` con subcomandos. En este paso solo `ingest-cierre`: `--cierre-json RUTA` (obligatorio), `--db RUTA` (opcional; por defecto `default_db_path()`).
2. Lógica (función `ingest_cierre(cierre_path, db_path) -> dict`, separada del `main` para poder probarla):
   - Lee el JSON, calcula `sha256` del archivo.
   - Por cada `fixtures[i]`, `allocations_by_id = {a["selection_id"]: a for a in execution_ticket.allocations}`.
   - Por cada `comparisons[j]` con `selection_id`: arma la fila con `fixture_id`, `bwin_event_id`, `league_id`, `kickoff_utc`, `market_family`, `canonical_key`, `market_header_literal`, `selection_literal`; `odd = float(c["odd"])` dentro de try/except (si no convierte, salta la fila y cuéntala como `skipped_bad_odd`); `p_model_raw = qd.get("p_model_raw", qd.get("p_model"))`; `p_model_eff = qd.get("p_model")`; `p_market_fair_open = qd.get("p_market_fair")` (y el mismo valor para `_last`); `ev_model`, `evaluation_lane`, `bet_authorized` (como 0/1); `stake_pct = allocations_by_id.get(sid, {}).get("stake_pct_bank", 0.0)`; `odd_open_utc = odd_last_utc = cierre["evaluated_at_utc"]`.
   - Llama a `upsert_observation`. Devuelve contadores `{"inserted", "updated", "skipped_no_selection_id", "skipped_bad_odd"}`.
3. `main` imprime los contadores como JSON.
4. Test: arma un `cierre.json` sintético mínimo en un directorio temporal (2 fixtures, 3 comparaciones, una con `odd` inválido, una sin `selection_id`), ingiérelo dos veces y comprueba que la segunda vez todo es `updated` y que `odd_open` no cambió.
5. **Prueba real, solo lectura de `outputs/`, escribiendo en `/tmp`:**
   `F=$(ls -t outputs/discovery/2026-12-02*/hour_batches/*/packets/*/refresh/*/cierre.json | head -1)`
   `.venv/bin/python tools/ledger_cli.py ingest-cierre --cierre-json "$F" --db /tmp/ledger_prueba.sqlite`
   y comprueba que `inserted + skipped_*` es igual al total de `comparisons` de ese archivo.

Aceptación: test en verde y la prueba real cuadra. Anota los contadores reales en `docs/PLAN_PROGRESO.md`.
Commit: `feat(paso-4): ledger_cli ingest-cierre`.

---

### PASO 5 — Ingesta de resultados desde `liquidacion.json`

Archivos: `tools/ledger_cli.py` (nuevo subcomando `ingest-settlement`), `test/test_ledger_cli.py` (más casos).

1. **Antes de escribir código**, lee `bet_engine/markets/goal_grid_settlement.py`, función `settle_selection_record`, y anota las claves exactas que devuelve (estado y resultado de la selección). Las necesitas para el mapeo. Si no hay una clave que distinga ganada/perdida/void, **marca el paso BLOQUEADO (regla 11)** y anota qué claves hay.
2. Subcomando `ingest-settlement --liquidacion-json RUTA [--db RUTA]`. Mapeo: `status == "SETTLED"` con selección ganada → `result=1`; perdida → `result=0`; void/devuelta → `result=None` con `settlement_status="VOID"`; `NOT_SUPPORTED` → `result=None` con `settlement_status="NOT_SUPPORTED"`.
3. Del bloque `llm_decision` del documento (si es válido): guarda `llm_decision` (campo `decision`), `llm_stake_pct` y `llm_ratifies` **solo en la fila cuyo `selection_id` coincide** con el `selection_id` del bloque.
4. Si la fila no existe en el ledger (ese cierre no se ingirió), cuenta `missing_in_ledger` y no inventes la fila.
5. Test con un `liquidacion.json` **sintético** construido según las claves que viste en el punto 1.

Aceptación: test en verde. Anota en `docs/PLAN_PROGRESO.md` las claves reales que usaste.
Commit: `feat(paso-5): ledger_cli ingest-settlement`.

---

### PASO 6 — Informe modelo vs mercado y CLV (`report`)

Archivos: `bet_engine/ledger/metrics.py` (funciones puras), `tools/ledger_cli.py` (subcomando `report`), `test/test_ledger_metrics.py`.

1. En `metrics.py` (solo funciones puras, sin acceso a archivos):
   - `bootstrap_ci(values: list[float], *, reps=2000, seed=42, alpha=0.05) -> tuple[float, float]` (percentiles; usa `random.Random(seed)`).
   - `paired_brier_diff(rows) -> list[float]`: por fila con `p_model_raw`, `p_market_fair_last` y `result` no nulos, devuelve `(p_market - y)^2 - (p_model - y)^2` (positivo = el modelo es mejor que el mercado).
   - `clv_fair(rows) -> list[float]`: por fila con `p_market_fair_open` y `p_market_fair_last` no nulos, `p_market_fair_last / p_market_fair_open - 1` (positivo = el mercado se movió a favor de lo tomado).
   - `roi_flat(rows) -> dict`: sobre filas con `bet_authorized == 1`, `result` no nulo y `stake_pct > 0`: `staked = suma(stake_pct)`, `profit = suma(stake_pct * (odd_open * result - 1))`, `roi = profit / staked` si `staked > 0`.
2. Subcomando `report --db RUTA [--min-n 30]`: imprime JSON con, por `market_family` y total: `n`, media de Brier modelo y mercado, media de la diferencia pareada con su IC 95 %, media de CLV con su IC 95 %, y ROI plano. **Si `n < min-n` no imprimas los IC**; en su lugar `"ic": "n_insuficiente"`.
3. Tests con datos sintéticos: caso en que el modelo es mejor, caso en que es peor, `n` pequeño, resultados deterministas con la misma semilla.

Aceptación: tests en verde; ejecutar `report` sobre `/tmp/ledger_prueba.sqlite` (sin resultados) no falla y devuelve `n = 0` sin excepciones.
Commit: `feat(paso-6): informe ledger modelo vs mercado, CLV y ROI`.

---

### PASO 7 — Intervalo de confianza de la mejora de Brier en el artefacto de calibración

Problema: el artefacto compara contra una constante y no incluye el IC que su propio esquema documenta (`brier_improvement_ci95_low`).

Archivos: `tools/generate_calibration_artifact.py`, `config/calibration/goals_ft_domestic_league.json` (se regenera), test nuevo `test/test_calibration_ci.py`.

1. Lee `tools/generate_calibration_artifact.py` completo. En la función `main`, tras calcular `baseline_brier`, añade el cálculo con las filas del CSV: `window == "L20"`, `in_split_2248_test == "True"`, `stratum != "NATIONAL_TEAM"`. **Antes de seguir, comprueba que obtienes n = 2197 y Brier medio 0.236105.** Si no, marca el paso BLOQUEADO (regla 11).
2. Por fila: `d_i = (obs_rate - y_i)^2 - (p_i - y_i)^2` con `y_i = int(actual_o25)`, `p_i = float(p_over_2_5)`, `obs_rate` la tasa observada del subconjunto. Bootstrap pareado de la media de `d_i`: 2000 réplicas, semilla 42, percentiles 2.5 % y 97.5 %. Pon la lógica en una función pura `paired_bootstrap_mean_ci(values, reps=2000, seed=42)` dentro del propio script, para poder probarla.
3. Añade a `aggregate` las claves `brier_improvement_mean`, `brier_improvement_ci95_low` y `brier_improvement_ci95_high` (redondeadas a 6 decimales). No cambies ninguna otra clave.
4. Regenera el artefacto: `PYTHONPATH=. .venv/bin/python tools/generate_calibration_artifact.py`. Muestra `git diff config/calibration/goals_ft_domestic_league.json`: solo deben cambiar `generated_utc` y las claves nuevas.
5. Test: `paired_bootstrap_mean_ci` con datos sintéticos conocidos (por ejemplo todos iguales a 0.01 → IC cerca de 0.01) y que con la misma semilla el resultado se repite. Comprueba también que el artefacto regenerado sigue siendo aceptado: ejecuta `test_auditoria_hour_batches_p0` y cualquier test que cargue `calibration_accreditation`.
6. **No cambies la lógica de acreditación** (`calibration_accreditation.py`). Solo anota en el progreso si `brier_improvement_ci95_low` es mayor o menor que 0.

Aceptación: n = 2197, Brier 0.236105 reproducidos; artefacto regenerado y aceptado; tests en verde.
Commit: `feat(paso-7): IC bootstrap de la mejora de Brier en el artefacto de calibración`.

---

### PASO 8 — Diagnóstico del sesgo local / over 2.5 (SOLO informe, no se corrige nada)

Hallazgo: en el subconjunto OOS el modelo predice 40.9 % de victoria local y ocurrió 46.6 %; over 2.5 predice 55.3 % y ocurrió 58.9 %; media de `lambda_home` 1.541 contra 1.714 goles locales reales (la media de `lambda_away` es 1.379 contra 1.365 reales).

Archivo nuevo: `tools/diagnose_home_bias.py`. **Prohibido modificar `bet_engine/modeling/distributions.py`.**

1. Lee el CSV con las mismas filas que el Paso 7, ordénalas por `kickoff_utc` y divídelas en dos mitades temporales (primera 50 % = ajuste, segunda 50 % = evaluación).
2. En la mitad de ajuste: `fh = suma(hg)/suma(lambda_home)` y `fa = suma(ag)/suma(lambda_away)`.
3. En la mitad de evaluación calcula, para (a) las probabilidades originales del CSV y (b) las recalculadas con `dixon_coles_joint_grid(lambda_home*fh, lambda_away*fa, rho=-0.04, max_goals=12)` sumando celdas (local: i>j; empate: i==j; visitante: i<j; over 2.5: i+j>=3): predicción media, tasa observada, `brier_score`, `log_loss` y `expected_calibration_error` de `p_home`, `p_over_2_5` (binarios con `pairs=[(p, y)]`).
4. Escribe `audit/diagnostico_sesgo_local/diagnostico.json` con `fh`, `fa`, n de cada mitad y la tabla (a) vs (b). Imprime también un resumen legible.
5. Test mínimo (`test/test_diagnose_home_bias.py`) de la función de cuadrícula→probabilidades con una cuadrícula sintética donde la suma cae en los 3 resultados.

Aceptación: el script corre y produce el JSON. **Anota en `docs/PLAN_PROGRESO.md` los números principales** (`fh`, `fa` y la tabla original vs recalculada) y continúa con el siguiente paso. **No apliques el factor en el modelo**: la decisión es del usuario, porque cambiar `distributions.py` invalida `code_hashes` del artefacto de calibración (habría que regenerarlo) y exige su OK explícito. Déjalo como pregunta pendiente para el reporte final.
Commit: `feat(paso-8): diagnóstico de sesgo local y over (solo informe)`.

---

### PASO 9 — Copia de seguridad del ledger y los artefactos

Archivo nuevo: `tools/backup_ledger.py`; test `test/test_backup_ledger.py`.

1. Argumentos: `--dest RUTA` (obligatorio, carpeta que ya existe), `--db RUTA` (opcional).
2. Crea `<dest>/bet-tactical-backup_<YYYYmmddTHHMMSSZ>/` y copia: el ledger **usando `sqlite3.Connection.backup`** (no `shutil.copy`, para que sea consistente), `config/calibration/*.json` y `audit/**/*.json` y `*.csv`.
3. Escribe `MANIFEST.json` con ruta relativa, tamaño y `sha256` de cada archivo copiado.
4. **Nunca** copia `config/.env`, `.env*` ni `outputs/discovery`. No borra nada. Si la carpeta de destino ya existe, aborta.
5. Test en directorios temporales: el manifiesto coincide con los archivos y no aparece ningún `.env`.

Aceptación: test en verde. Prueba real con `--dest /tmp` y comprueba el `MANIFEST.json`.
Commit: `feat(paso-9): copia de seguridad verificable del ledger y artefactos`.

---

### PASO 10 — (OPCIONAL: en modo autónomo se SALTA) Envoltorio para lanzar la investigación por CLI

**En el modo autónomo no ejecutes este paso.** Exige que el usuario elija qué CLI usar (hay `codex` y `gemini` en su equipo) y confirme que sus términos de uso permiten el modo no interactivo. Márcalo como `OMITIDO (requiere decisión del usuario)` en `docs/PLAN_PROGRESO.md`, deja anotada esa pregunta para el reporte final y pasa al Paso 11. Solo si el usuario lo pide expresamente en el prompt de arranque, ejecuta lo que sigue.

Archivo nuevo: `tools/run_research_cli.py` y `config/research_cli.json`.

1. Ejecuta `<cli> --help` de cada CLI elegido para descubrir la bandera no interactiva. No supongas la sintaxis. Anota los comandos en `config/research_cli.json` con el marcador `{prompt_file}`.
2. Lee `bet_engine/context/research_parser.py` y un informe real aceptado (`events/*/research/responses/gemini_*.md` con tamaño mayor de 300 bytes) para saber qué encabezados exige el parser (`fixture_id`, `event_id`, fecha de generación, corte prepartido). Tu wrapper debe exigir esos campos en la respuesta y **no marcar nunca un informe como aceptado** (eso lo decide `hour-batch-refresh`).
3. Entrada: la ruta de `events/<FID>/research/requests/encargo_<provider>_<EID>_<mode>.md`. Salida: `events/<FID>/research/responses/<provider>_<EID>_<mode>.md`, solo si la respuesta tiene más de 300 bytes y trae los encabezados exigidos; si no, no escribe nada.
4. **Dry-run por defecto**: imprime el comando exacto. Solo ejecuta con `--execute`. **No uses `--execute` tú mismo durante la implementación.**
5. Tiempo máximo por llamada: 300 s. Nunca sobrescribe una respuesta existente.

Aceptación: el dry-run imprime comandos correctos para un `encargo_*.md` real (solo lectura).
Commit: `feat(paso-10): envoltorio de investigación por CLI (dry-run por defecto)`.

---

### PASO 11 — Actualizar la documentación operativa

Archivos: `CLAUDE.md`, `AGENTS.md`, nuevo `docs/LEDGER_Y_CLV.md`.

1. En `CLAUDE.md` §2 (Carril 2) y §4 (punto 9) añade, **sin borrar nada existente**, estas reglas:
   - "El stake del bloque de decisión no puede superar `stake_pct_bank` de la asignación de `execution_ticket` ni elegir una selección sin asignación. Solo puedes vetar o reducir. `check-cierre-decision` lo valida."
   - "Los props de jugador están en modo exploratorio (`PROPS_EXPLORATORY_ONLY = True` en `staking_and_policy.py`): `PICK_TACTICO_PROP` solo procede si el usuario reactiva el flag. Tope 0.75 %."
2. Añade la misma regla de monotonía en una línea de `AGENTS.md` §6.
3. Crea `docs/LEDGER_Y_CLV.md` (máx. 60 líneas): qué guarda el ledger, los 3 comandos (`ingest-cierre`, `ingest-settlement`, `report`), cómo interpretar `paired_brier_diff` y `clv_fair`, que `odd_last` es "última captura previa al kickoff" y no un cierre verdadero, y la nota de n mínimo (≈80 selecciones para CLV, ≈1600 para ROI; estimaciones orientativas).

Aceptación: `git diff CLAUDE.md AGENTS.md` solo muestra líneas añadidas.
Commit: `docs(paso-11): reglas de monotonía, props exploratorios y guía del ledger`.

---

## D. FUERA DE ESTE PLAN (no lo hagas; necesita decisión o un modelo más capaz)

- Modificar `bet_engine/modeling/distributions.py` (corrección del sesgo local/over, ratings de ataque/defensa con decaimiento temporal y xG).
- Calibración por grupos de ligas y artefactos para 1X2, BTTS y córners.
- Segundo origen de cuotas (`betano-scraper`, `caliente-scraper`), referencia sharp y cierre verdadero para CLV.
- Partir `generate_context.py`, `prematch_steps.py` y `multi_orchestrator.py`; retirar los `*_v10xx`.

---

## E. REGISTRO Y REPORTES

### E.1 Línea de progreso (al terminar CADA paso; se añade a `docs/PLAN_PROGRESO.md` y se continúa)

```
PASO N — <título> — ESTADO: COMPLETO | BLOQUEADO | OMITIDO
Archivos creados/modificados: <lista>
Tests: nuevos <n> (OK/fallo) · suite completa: tests/failures/errors (línea base: <números del Paso 0>)
Criterio de aceptación: CUMPLIDO | NO CUMPLIDO — <evidencia breve>
Commit: <hash corto o "sin commit">
Discrepancias con el plan / motivo del bloqueo: <lista o "ninguna">
Pregunta pendiente para el usuario: <texto o "ninguna">
```

### E.2 REPORTE FINAL (una sola vez, al terminar todos los pasos ejecutables)

Responde en el chat, en español, con:
1. Una tabla con los pasos 0 a 11: estado, hash de commit y una frase.
2. Números de tests: línea base del Paso 0 frente a la suite completa final.
3. Los resultados que importan: contadores de la prueba real del Paso 4, si `brier_improvement_ci95_low` es mayor o menor que 0 (Paso 7) y la tabla original vs recalculada del Paso 8.
4. Las preguntas pendientes para el usuario (Paso 8: ¿aplicar el factor de sesgo?; Paso 10: ¿qué CLI usar?; cualquier paso bloqueado).
5. El hash de partida del Paso 0 y la rama, para que el usuario pueda revisar con `git log <hash>..HEAD`.
