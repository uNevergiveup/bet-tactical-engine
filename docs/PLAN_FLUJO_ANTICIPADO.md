# PLAN_FLUJO_ANTICIPADO — Correr el flujo 1–2 días antes, solo con Bwin, con todos los mercados, y dejarlo listo para ejecutar esta noche

Destinatario: Claude Code, modo AUTÓNOMO. Rama: la actual. No crear ramas, no hacer push.
Fecha del plan: 2026-12-04 (≈02:15 hora de Madrid), versión 2 (incorpora: todos los mercados y props de jugador sin XI confirmado). El primer partido del día es en unas 12 horas, así que el orden de los pasos prioriza dejar un flujo ejecutable cuanto antes.
Cómo usarlo: pegar este documento completo como único prompt de arranque.

---

## 0. Decisiones del usuario (no se discuten, se implementan)

1. **Solo Bwin.** El usuario está en Madrid: Betano y Caliente no están disponibles y otras casas piden documentación que no tiene. No añadas ni toques scrapers de otras casas ni comparación entre casas. El devig y la referencia de mercado siguen siendo los de Bwin.
2. **Correr antes.** Quiere ejecutar el flujo 1 o 2 días antes del partido, revisar si hay cuotas "rescatables" (candidatos de Nivel A) y, si no hay, pasar al día siguiente. Motivo: capturar cuotas frescas antes de que bajen, y porque algunos mercados desaparecen o se cierran cerca del inicio.
3. **No esperar al XI oficial para analizar.** Se opera con alineación probable y un indicador de riesgo, y el XI oficial (T-75) confirma, reduce o veta después. Esto vale también para **props de jugador**: no se descartan por no tener XI confirmado. Un jugador con rol estable (siempre en la misma posición, titular casi siempre, p. ej. un extremo o un delantero fijo) se analiza con normalidad; un jugador que rota de posición (p. ej. un centrocampista que a veces juega de central) o con poco historial se marca como `ROTA`/`INESTABLE` y queda en vigilancia, no se descarta en silencio. El análisis debe considerar contra quién juega (qué concede el rival, estilo del partido), no solo las estadísticas del jugador.
   **Regla de Bwin para props de jugador (dada por el usuario, a verificar en el texto del mercado):** si el jugador no está en la alineación oficial (no es titular), la selección de ese jugador se **anula** y se devuelve el stake (solo esa selección, no el resto del boleto). Si es titular y sale sustituido al minuto 10 o 20, la apuesta sigue viva y se gana o se pierde según lo ocurrido. Consecuencia: no tener el XI no hace perder dinero en un prop; el riesgo real es que el jugador cambie de posición o rol, que salga pronto y no dé sus minutos, o que la cuota cambie cuando se publique el XI.
4. **Props siguen con stake 0.** `PROPS_EXPLORATORY_ONLY` se queda en `True` (no hay calibración ni muestra liquidada para props). Analizar, listar y registrar un prop en el ledger no es autorizarlo: el usuario decidirá reactivarlo cuando el ledger acumule evidencia.
5. **El scraper no debe quedarse corto.** Quiere que capture todos los mercados de cada partido y que se pueda comprobar que lo hizo.
6. **Todos los mercados, sin listas cerradas.** El sistema no debe limitarse a goles, 1X2, doble oportunidad, BTTS, córners y resultado y goles. Hay competiciones y partidos que abren tiros, estadísticas, tarjetas, faltas, props de jugador y otros. Todo mercado capturado debe quedar clasificado, visible en el inventario y registrado en el ledger. "Explorar todo" significa ver y registrar todo; el stake sigue las reglas de política existentes (una familia sin modelo calibrado no se autoriza, pero tampoco se pierde).
7. **Objetivo de esta noche:** ejecutar un lote, ver si los prefinalistas tienen sentido y dejar todo registrado en el ledger (cuota de apertura incluida) para medir después si apostar temprano rinde más que esperar.

---

## A. Reglas de operación (obligatorias)

1. Trabaja solo en la rama actual. Nada de `git push`, `git checkout -b`, `git switch`, `git reset --hard`, `git stash`, `git clean`, `git add -A`, `git add .`, `git commit -a`. `git add` solo con rutas explícitas.
2. Crea la lista de tareas (una por paso) y divide cada paso en subtareas por numeral. La última subtarea de cada paso es "verificar criterio y commitear".
3. Mantén `docs/PLAN_PROGRESO_ANTICIPADO.md` (sin commitear). Tras cada paso: `PASO N — título — ESTADO: COMPLETO | OMITIDO | BLOQUEADO`, archivos tocados, resultado de la verificación, hash del commit, pregunta pendiente. Al arrancar, léelo: si existe, retoma en el primer paso no completado.
4. Si un paso falla la verificación, corrige como máximo 2 veces. Si sigue fallando, revierte solo tus cambios de ese paso, márcalo BLOQUEADO con el motivo y sigue con los pasos que no dependan de él.
5. Tests: runner `.venv/bin/python -B tools/run_offline_tests.py`; módulo suelto: `PYTHONPATH=test:. .venv/bin/python -m unittest <modulo> -v`. Ningún paso puede aumentar fallos ni errores respecto a la línea base del Paso 0. Cada función nueva lleva su test en `test/`. Los tests no escriben en `outputs/` (usa `tempfile`).
6. **No ejecutes nada con red**: ni `scraper_bwin.py`, ni `discover_fixtures.py`, ni `prematch_steps.py phase1-run`, ni `hour-batch-prepare/refresh/research` reales, ni nada con `--confirm-external`, ni API-Football. No leas `config/.env`. La ejecución real la hace el usuario con el runbook del Paso 6. Verifica con tests, con datos ya existentes en `outputs/` (solo lectura) y con copias en `/tmp`.
7. NO cambies: umbrales (`calibration_accreditation.py`, constantes de `staking_and_policy.py`), `distributions.py`, ni nada que invalide los `code_hashes` de `config/calibration/*.json`. Tampoco `PROPS_EXPLORATORY_ONLY`: los props se analizan y se registran, pero su stake sigue en 0 hasta que el usuario lo reactive. Las propuestas de umbral van como pregunta pendiente.
8. Ledger real: `outputs/ledger/ledger.sqlite`. Antes de cualquier prueba que escriba, copia a `/tmp/ledger_prueba.sqlite`. Migraciones solo aditivas (`ADD COLUMN`/tablas nuevas con valor por defecto), idempotentes y compatibles hacia atrás.
9. Todo hook nuevo dentro de `prematch_hour_batch.py`/`prematch_steps.py` va envuelto en `try/except Exception` que registra una advertencia y NUNCA aborta `prepare`, `refresh` ni `settle`.
10. Archivos con cambios previos sin commitear (`git status --short` al inicio): anótalos como PREEXISTENTE_SUCIO; puedes editarlos si el paso lo exige, pero no los incluyas en tus commits. En particular `config/competition_registry.json` no es tuyo.
11. Funciones idempotentes: correrlas dos veces no duplica filas ni cambia resultados.
12. Solo biblioteca estándar de Python salvo lo que el repo ya use (Playwright en el scraper). No toques `requirements.txt`.
13. Estilo del repo: español, `from __future__ import annotations`, type hints, funciones pequeñas y puras cuando se pueda, sin `print` en módulos de librería (solo en `tools/*.py`). Commits: `tipo(ámbito): resumen`.
14. No inventes datos ni nombres de función. Si un hecho de la sección B no se cumple, anótalo en el progreso y adapta el paso en lugar de forzarlo.
15. Cambios al scraper (`scraper_bwin.py` y relacionados): mínimos, y todo comportamiento nuevo va detrás de una bandera **apagada por defecto**. Lo que no se pueda probar sin red se deja así y se verifica con el smoke test del runbook.
16. **Prioridad si el contexto o el tiempo se agotan:** Pasos 0, 1, 1B, 5 y 6 son el mínimo para ejecutar esta noche. Los pasos 2, 3, 4 y 4B mejoran el flujo pero no bloquean la ejecución.
17. **Ninguna lista cerrada de mercados nueva.** Si necesitas filtrar por familia, filtra por una propiedad (tiene modelo, tiene devig, es de jugador), no por una lista fija de nombres.

---

## B. Hechos ya verificados (de los planes anteriores) y supuestos a comprobar

Verificados el 2026-12-02/03:
- Raíz `~/Projects/bet-tactical-engine`, Python `.venv/bin/python`, tests en `test/`.
- Flujo `hour_batches`: descubrimiento de fixtures (API-Football) → identidad Bwin (scraper Playwright) → histórico → motor → `prefinalistas_quant_auto.json` → research opcional → `hour-batch-refresh` con XI confirmado → cierre del LLM → `hour-batch-settle`.
- Carpeta de un lote: `outputs/discovery/<RUN>/hour_batches/<HORA>/packets/<PACKET>/` con `lote.json`, `lote_evidencia.json`, `prefinalistas_quant_auto.json`, `events/<EVENT_ID>/catalogo.json`.
- `lote.json → fixtures[] → priced_and_linked_options[]` con `selection_id, market_family, canonical_key, odd (string), model_evidence, quant_policy{status, bet_authorized, p_model_raw, p_model, p_market_fair, market_overround, ev_model, ev_conservative_low, raw_sample_n, effective_sample_n, calibration_level, blocking_reasons, correlation_axis}`.
- `prematch_hour_batch.py::_build_auto_quant_shortlist(packet)` arma el shortlist solo con opciones `bet_authorized` (o props candidatos), EV ≥ 5 %, máx. 2 por partido y 3 prefinalistas.
- Dos carriles: `QUANT_CALIBRATED` (colectivos) y `TACTICAL_PROP_LLM_GATED` (props de jugador). `evaluate_player_prop_quant` en `bet_engine/markets/staking_and_policy.py`; el plan del 2026-12-02 (Paso 2) pone props en modo exploratorio con tope 0,75 %.
- Ledger SQLite con `bwin_quotes` (≈189 877 cuotas), `observations` (esquema en el plan del 2026-12-03), tabla `fixtures` con `league_id`.
- Archivos del scraper y descubrimiento (tamaños aproximados): `scraper_bwin.py` (~892 líneas), `bwin_discovery.py`, `bwin_market_preflight.py`, `bwin_manual_links.py`.
- `goal_grid_settlement.settle_goal_grid_selection` solo liquida familias de la cuadrícula de goles (GOALS_FT, GOALS_TEAM, MATCH_RESULT_1X2, DOUBLE_CHANCE, BTTS, DRAW_NO_BET, MULTIGOAL_TEAM, RESULT_AND_GOALS); `EUROPEAN_HANDICAP_1X2` y `HANDICAP_1_2` devuelven NOT_SUPPORTED. Las demás familias (córners, tiros, tarjetas, props) no tienen liquidación paper todavía.
- Sesgo conocido del modelo (L20, clubes, OOS n=2197): infravalora victoria local (−5,7 pp) y over 2,5 (−3,6 pp); sobrestima empate (+2,4 pp), visitante (+3,3 pp) y BTTS sí (+1,4 pp). Solo `GOALS_FT` tiene artefacto de calibración.
- Línea base de tests conocida al 2026-12-03: 1284 tests / 23 failures / 55 errors / 82 skipped (vuelve a medirla en el Paso 0).

Supuestos que el Paso 0 debe comprobar (no los des por ciertos):
- Que el plan `PLAN_CORRECCION_FLUJO` (2026-12-03) esté parcial o totalmente aplicado. Lee `docs/PLAN_PROGRESO_FLUJO.md` y usa lo que ya exista (`ingest_lote_observations`, `settle-paper`, devig multivía) sin duplicarlo.
- Que `bwin_quotes` guarde varias capturas por partido con marca de tiempo.
- Que se pueda lanzar descubrimiento y `prepare` para una fecha futura (D+1, D+2).
- Que `prepare` no exija XI confirmado para correr.
- Que exista un comando que solo scrapee cuotas, sin gastar llamadas a API-Football.
- Que el motor evalúe hoy más familias de las que enumera este plan; el inventario del Paso 1B lo dirá.

---

## C. Pasos

### PASO 0 — Estado, línea base y verificaciones (sin cambios de código)
1. `git status --short`, `git branch --show-current`, `git log -5 --oneline`. Guarda PREEXISTENTE_SUCIO y el hash de partida.
2. Lee `docs/PLAN_PROGRESO_FLUJO.md` (si existe) y anota qué pasos de aquel plan quedaron COMPLETO/BLOQUEADO/OMITIDO.
3. Corre la suite completa y guarda tests/failures/errors/skipped como línea base.
4. Crea `docs/PLAN_PROGRESO_ANTICIPADO.md`.
5. Verifica y anota (solo lectura):
   - (a) **Ventana de descubrimiento.** Cómo se define (argumentos de `discover_fixtures.py` y `prematch_steps.py phase1-run`; nombres como `2026-12-03_1500_0300`). ¿Se puede pedir un día futuro entero? ¿`hour-batch-prepare` rechaza o degrada partidos con kickoff lejano? Anota los comandos exactos y los flags.
   - (b) **Uso del XI.** En qué punto de `prepare` y de `refresh` se usa la alineación; qué ocurre si no hay XI confirmado (¿aborta, degrada o ignora?). Qué claves de `football_context` existen sobre lesiones, sanciones, descanso y calendario.
   - (c) **Límites del scraper.** Lista cada tope, corte o condición de salida en `scraper_bwin.py`, `bwin_discovery.py` y `bwin_market_preflight.py`: constantes `MAX_*`, slices `[:N]`, `break`, timeouts, número de scrolls, rondas de "ver más", pestañas/categorías visitadas (incluidas las de tiros, estadísticas, jugadores y tarjetas), grupos de mercado colapsados, selecciones bloqueadas/suspendidas. Para cada uno anota archivo, línea, valor y si es configurable. Anota también qué metadatos de captura guarda hoy por evento.
   - (d) **`bwin_quotes`.** Esquema, columnas de tiempo, y sobre una copia en `/tmp`: cuántos fixtures tienen ≥ 2 capturas distintas y el rango de horas a kickoff de la primera captura.
   - (e) **Presupuesto de API-Football.** Dónde se cuentan las peticiones y cuántas gasta un fixture en `prepare`. Si el límite diario del plan está en código o config (sin leer `.env`), anótalo; si no, anótalo como desconocido.
   - (f) **Comando de solo cuotas.** ¿Existe un comando que re-scrapee cuotas de fixtures ya descubiertos sin llamar a API-Football? Si existe, anota su sintaxis; si no, anótalo (no lo crees en este plan).
   - (g) **Datos de alineación y de jugadores en los paquetes.** En `events/*/` de los lotes del 2026-12-03, qué hay disponible sobre titulares de partidos previos, lesiones, descanso y, por jugador, partidos recientes con minutos, posición y estadísticas, sin nuevas llamadas.
   - (h) **Familias de mercado.** Lista de valores distintos de `market_family` en los catálogos y en `lote.json` de los dos lotes del 2026-12-03, con conteos. Para cada familia: ¿tiene modelo en el motor?, ¿devig?, ¿liquidación (`settle_goal_grid_selection` u otra)? Localiza **toda lista cerrada de familias** en el código que filtre u omita mercados (shortlist, evaluador, `sync.py`, `priced_and_linked_options`, `bwin_evaluator`): archivo, línea, qué hace con lo que no está en la lista.
   - (i) **Props de jugador hoy.** Cómo se evalúa un prop (`evaluate_player_prop_quant` y quién lo llama): qué exige de la alineación (¿titular confirmado?), qué historial del jugador usa (nº de partidos, minutos, posición), si hay **ajuste por rival** (tiros, faltas o córners que concede, ritmo del partido) y qué modelo estadístico usa. Anota también si el catálogo de Bwin trae el texto de reglas del mercado y qué dice sobre la anulación cuando el jugador no participa.
6. Criterio: progreso creado y 9 verificaciones respondidas. Sin commit de código.

### PASO 1 — Auditoría de cobertura del scraper y metadatos de captura
Archivos: `tools/scrape_coverage_audit.py` (nuevo), cambios mínimos en el scraper solo si el Paso 0(c) encontró topes reales, tests.
1. `tools/scrape_coverage_audit.py --run-dir <dir> [--out <dir>]` (solo lectura). Por cada `events/*/catalogo.json`: nº de mercados, nº de selecciones, desglose por `market_family` y por encabezado de mercado. Marca:
   - `POCOS_MERCADOS`: partidos con menos de la mitad de la mediana de su misma competición/nivel.
   - `COINCIDE_CON_TOPE`: conteos iguales a algún tope hallado en 0(c).
   - `FAMILIA_AUSENTE`: una familia que otros partidos **de la misma competición** sí ofrecen (tiros, córners, tarjetas, props…) y este no. No marques como anomalía las familias que la competición no ofrece: hay competiciones y partidos que abren tiros y estadísticas y otros que no.
   - `MERCADO_DE_UNA_SELECCION` y mercados con selecciones sin cuota.
   Salida: JSON y un resumen en markdown con una tabla por partido, más la **matriz competición × familia** (qué familias ofrece cada competición).
2. Córrelo sobre los dos lotes del 2026-12-03 y pega el resumen en el progreso. Si encuentra partidos sospechosos, anótalos.
3. **Si el Paso 0(c) halló topes o cortes reales:** hazlos configurables (constantes con nombre, valor por defecto = comportamiento actual) y añade una bandera `--exhaustive` (apagada por defecto) que levante los topes, expanda todos los grupos y pestañas, y siga haciendo scroll/"ver más" hasta que el conteo se estabilice dos rondas seguidas, con un tiempo máximo por evento configurable. Registra por evento un bloque `capture_stats` en el artefacto que ya se guarda (grupos encontrados/expandidos, pestañas visitadas, rondas de scroll, timeouts, `truncated: true|false`, mercados vistos, selecciones bloqueadas). Si el scraper ya guarda algo equivalente, reutilízalo.
4. Si el scraper puede leer los contadores que la propia página muestra (pestañas con número de mercados), guarda `declared_market_count` y haz que la auditoría compare. Si no es viable, anótalo y no lo fuerces.
5. Si los cambios al scraper no se pueden probar sin red, limítate a las partes puras (conteo, estabilización, metadatos) con tests y deja el resto detrás de la bandera; anota en el progreso "requiere smoke test en vivo" (el runbook lo cubre).
6. Tests de la auditoría con catálogos sintéticos (uno completo, uno truncado en un tope, uno sin tiros en una competición que sí los ofrece, uno sin tiros en una competición que no los ofrece → sin bandera).
7. Criterio: tests OK, auditoría corre sobre datos reales sin escribir en `outputs/discovery`, sin regresiones. Commit.

### PASO 1B — Todos los mercados: inventario y fuera las listas cerradas
Archivos: `tools/market_family_inventory.py` (nuevo), cambios mínimos donde el Paso 0(h) halló listas cerradas, tests.
1. `tools/market_family_inventory.py --packet-dir <ruta>` (solo lectura). Por familia: nº de opciones, con cuota, con `p_market_fair` (devig), con modelo del motor, liquidables, autorizadas, bloqueadas y los 3 motivos de bloqueo más comunes. Incluye la matriz competición × familia del Paso 1. Salida JSON y markdown. Una fila especial `SIN_CLASIFICAR` cuenta lo que no pudo asignarse a ninguna familia.
2. Para cada lista cerrada hallada en 0(h):
   - Si excluir es correcto por falta de modelo (no se autoriza stake), **conserva la exclusión del stake** pero asegúrate de que la opción sigue en `lote.json`, llega al ledger como observación (Nivel C) y aparece en el inventario.
   - Si descarta en silencio mercados capturados (familias no reconocidas, encabezados nuevos), cámbialo a: familia no reconocida → clasificación por defecto (`OTHER` o la que ya use el repo), `quant_policy.status = "SIN_MODELO"`, `bet_authorized = False`, sin pérdida de datos.
   Cambios mínimos (más de ~80 líneas en un archivo → BLOQUEADO con propuesta). No toques umbrales ni políticas de stake.
3. Aclaración obligatoria en el código y en el inventario: "explorar todos los mercados" no autoriza stake en familias sin modelo calibrado; esas opciones quedan registradas para acumular evidencia.
4. Liquidación de familias nuevas (opcional, solo si cabe): si el Paso 0 mostró que el ledger o `api_fixture_stats` ya guardan estadísticas finales de equipo (córners, tiros, tarjetas), implementa en `bet_engine/ledger/paper_settlement.py` (o el módulo equivalente) la liquidación de conteos de equipo con líneas over/under, reutilizando `_map_outcome` y dejando `NOT_SUPPORTED` lo demás. Máx. ~80 líneas con tests. Props de jugador: no los liquides en este plan; deja la pregunta pendiente (qué endpoint de estadísticas por jugador usar y cuánto cuesta en llamadas).
5. Tests: catálogo sintético con una familia desconocida → la opción llega a `priced_and_linked_options` con `SIN_MODELO` y no se pierde; el inventario cuenta cada familia correctamente.
6. Criterio: tests OK, inventario corre sobre los dos lotes del 2026-12-03 y se pega en el progreso, sin regresiones. Commit.

### PASO 2 — Historial de cuotas y ciclo de vida de mercados (ledger)
Archivos: `bet_engine/ledger/lifecycle.py` (nuevo), `tools/ledger_cli.py` (subcomando), migración aditiva, tests.
1. Con lo averiguado en 0(d), funciones puras sobre `bwin_quotes` (sin red): primera y última captura de cada `(fixture_id, selection_id)`; selecciones que **desaparecen** antes del kickoff (estaban en una captura y faltan en la siguiente); movimiento relativo de cuota entre la primera y la última captura, con su signo.
2. `ledger_cli.py lifecycle-report --db <ruta> [--since YYYY-MM-DD]`: por `market_family` (todas las que existan, no una lista fija) y por tramo de horas a kickoff (>36 h, 24–36, 12–24, 6–12, <6): nº de selecciones con ≥ 2 capturas, % que desaparece antes del kickoff, mediana de horas a kickoff de la desaparición, distribución del movimiento de cuota (mediana, percentiles 10/90, % que baja, % que sube). Si hay menos de 2 capturas por partido, imprime `INSUFICIENTE: se necesitan ≥ 2 capturas` en lugar de cifras (el runbook las generará).
3. Migración aditiva en `observations`: `hours_to_kickoff_open REAL` (horas entre la primera captura y el kickoff). Rellénala en `ingest_lote_observations` si existe; si no existe todavía, déjalo anotado como dependencia.
4. Tests con cuotas sintéticas (una que baja, una que sube, una que desaparece, un fixture con una sola captura).
5. Verificación real sobre una copia del ledger en `/tmp`: pega el resultado (aunque diga INSUFICIENTE).
6. Criterio: tests OK, comando funciona sobre la copia. Commit.

### PASO 3 — Escáner por horizonte (D+1, D+2, …) y recaptura
Archivos: `tools/horizon_scan.py` (nuevo), test.
1. Con lo averiguado en 0(a), crea un envoltorio que, para una lista de fechas objetivo, encadene los comandos ya existentes (descubrimiento → scraper → `hour-batch-prepare` → ingesta al ledger) y evalúe candidatos. Argumentos: `--start-date YYYY-MM-DD` (por defecto mañana), `--max-days 3`, `--min-candidates 1`, `--all-days`, `--max-api-calls N`, `--plan-only` (por defecto) y `--execute --confirm-external`.
2. En `--plan-only` imprime los comandos exactos por día y la estimación de llamadas a API-Football (0(e)). En `--execute` los ejecuta uno a uno con `subprocess` (inyectable para tests), en orden de fecha, y **se detiene en el primer día que alcance `--min-candidates` candidatos de Nivel A** (cuenta los de `prefinalistas_quant_auto.json`), salvo `--all-days`. Antes de cada día comprueba que la estimación acumulada no supere `--max-api-calls`; si la supera, aborta con mensaje claro.
3. Escribe `horizon_summary.json` y `.md`: por día, fixtures, opciones evaluadas (por familia, usando el inventario del Paso 1B), opciones autorizadas, candidatos de Nivel A, mercados vistos por partido, llamadas de API gastadas y ruta del paquete.
4. Si el descubrimiento no admite una fecha futura (0(a)), deja el envoltorio en modo `--plan-only` con los pasos manuales documentados y márcalo parcial en el progreso. No toques el descubrimiento si el cambio pasa de ~80 líneas.
5. Recaptura: si 0(f) encontró un comando de solo cuotas, documéntalo en el runbook y haz que `horizon_scan.py --plan-only` lo imprima como "recaptura sugerida" (a T-24 h, T-12 h y T-3 h). Si no existe, no lo crees: pregunta pendiente para el usuario.
6. Tests con runner falso: día 1 sin candidatos y día 2 con candidatos → se detiene en el día 2; con `--all-days` recorre los 3; el presupuesto de API excedido aborta.
7. Criterio: tests OK, sin red, sin regresiones. Commit.

### PASO 4 — Modo "sin XI confirmado" (provisional) y riesgo de alineación
Archivos: `bet_engine/markets/lineup_risk.py` (nuevo), `prematch_hour_batch.py` (hook y función nueva), tests.
1. `lineup_risk(football_context) -> {"level": "BAJO"|"MEDIO"|"ALTO"|"DESCONOCIDO", "reasons": [...]}`, función pura que usa solo lo que ya esté en el contexto (0(b) y 0(g)): días de descanso, competiciones con calendario cargado (copas, competición europea entre semana), jugadores en parte médico o sancionados, final de temporada, si el XI está confirmado. Es el riesgo **del equipo** (rotaciones masivas); el riesgo **del jugador** va en el Paso 4B. Las reglas y sus cortes son constantes con nombre marcadas PROVISIONAL. Si falta información, devuelve `DESCONOCIDO` (nunca inventa).
2. Hook en `prepare` (regla 9): si no hay XI confirmado y 0(b) mostró que `prepare` no lo exige, no cambies el comportamiento del motor; solo añade a cada fixture de `lote.json` las claves aditivas `lineup_status` (`PROBABLE`|`CONFIRMADO`) y `lineup_risk`. **No alteres `quant_policy`.** Si hoy `prepare` exige XI y relajarlo requiere más de ~80 líneas, deja el paso BLOQUEADO con la propuesta en el progreso.
3. `_build_provisional_shortlist(packet)`: parte del shortlist de Nivel A de **cualquier familia que el motor autorice** (sin lista cerrada, regla 17). Excluye `lineup_risk` ALTO (con motivo en `descartados`). Para cada candidato añade `phase`, `lineup_status`, `lineup_risk`, `stake_pct_engine` (el que calculó el motor, sin tocar) y `stake_pct_provisional = stake_pct_engine × PROVISIONAL_STAKE_FACTOR`, con `PROVISIONAL_STAKE_FACTOR = 0.5` como constante con nombre fuera de `staking_and_policy.py`. Escribe `prefinalistas_provisionales.json` en el paquete con tres secciones: `candidatos`, `descartados` y `props_exploratorios` (esta última la rellena el Paso 4B; si no se ejecuta, queda vacía). Esta lista **no alimenta** `research` ni `refresh` por sí sola: a T-75 `refresh` re-evalúa con XI real y manda; el ledger conserva `odd_open`.
4. Pregunta pendiente para el usuario: ¿qué factor de stake quiere aplicar a picks provisionales antes de tener el XI (0,5 propuesto) y si quiere permitir apostar con riesgo MEDIO?
5. Tests: fixture sintético con descanso corto → `ALTO`; sin datos → `DESCONOCIDO`; una opción de familia no habitual autorizada por el motor → aparece en `candidatos` (no hay lista cerrada); resultado determinista. Los props se prueban en el Paso 4B.
6. Criterio: tests OK, `quant_policy` intacto (test de regresión que compare opciones antes/después). Commit.

### PASO 4B — Props de jugador sin XI confirmado: perfil de rol (depende del Paso 4)
Archivos: `bet_engine/markets/player_role.py` (nuevo), integración en `_build_provisional_shortlist`, tests.
Objetivo: que el sistema pueda decir "este jugador, de rol estable, juega mañana contra tal rival y su prop tiene sentido", sin exigir el XI oficial, y que distinga a los jugadores estables de los que rotan.
1. `player_role_profile(history, *, n=8, injured=False, suspended=False) -> dict`, función pura sobre los últimos `n` partidos del jugador (datos de 0(g); sin llamadas nuevas). Devuelve `starts_rate`, `avg_minutes`, `main_position`, `position_consistency` (fracción de partidos en la posición modal), `sample_n`, `p_start_est` y `level`:
   - `ESTABLE`: `sample_n ≥ 5`, `starts_rate ≥ 0.75`, `position_consistency ≥ 0.80`, `avg_minutes ≥ 60`, sin lesión ni sanción.
   - `ROTA`: titularidad entre 0,40 y 0,75, o posición modal entre 0,50 y 0,80 (jugadores que cambian de rol).
   - `INESTABLE`: `starts_rate < 0.40` o la posición cambia con frecuencia.
   - `NO_DISPONIBLE`: lesionado o sancionado.
   - `DESCONOCIDO`: `sample_n < 5`.
   Todos los cortes son constantes con nombre marcadas PROVISIONAL.
2. Integración: para cada prop del paquete que el motor ya evalúe, añade al candidato (sección `props_exploratorios` de `prefinalistas_provisionales.json`): perfil, `p_start_est`, `p_model_cond` (la probabilidad que ya calcula el motor, condicional a que el jugador juegue), y `p_void_est = 1 − p_start_est` (probabilidad de que la selección se anule). **No multipliques `p_model_cond` por `p_start_est`**, ni en over ni en under: como el prop se anula si el jugador no es titular, la probabilidad de ganar condicionada a que la apuesta siga viva es `p_model_cond`. `p_start_est` solo sirve para informar de la probabilidad de anulación y del capital inmovilizado. Comprueba que `p_model_cond` contemple la salida temprana (minutos esperados, lesión, cambio táctico); si el motor no la contempla, anótalo como limitación. El stake de todo prop es 0 mientras `PROPS_EXPLORATORY_ONLY` sea `True`; el ledger los registra con `lineup_status`.
   - `ESTABLE` → entra en `props_exploratorios`.
   - `ROTA` → entra marcado `ROL_VARIABLE` y con aviso de reevaluar con el XI oficial.
   - `INESTABLE`, `DESCONOCIDO`, `NO_DISPONIBLE` → van a una lista `en_vigilancia` con motivo; no se descartan en silencio y se reevalúan a T-75.
3. **Ajuste por rival.** Con lo averiguado en 0(i): si la evaluación del prop ya usa al rival (tiros, faltas o córners que concede, ritmo del partido, estilo), expón esos factores en el informe del Paso 5. Si no los usa, no construyas el ajuste esta noche: marca cada prop con `PROP_SIN_AJUSTE_RIVAL` y deja la pregunta pendiente para el usuario (es la parte que diferencia a un delantero contra un rival que deja disparar de uno contra un rival que bloquea).
4. **Regla de anulación de Bwin (dada por el usuario).** Usa `void_rule = "ANULA_SI_NO_TITULAR"` para los props de jugador. Si 0(i) halló el texto de reglas del mercado en el catálogo, guárdalo como `void_rule_text` y compáralo: si contradice al usuario (p. ej. el mercado exige que el jugador "participe" y cuenta a quien entra desde el banquillo), anótalo como discrepancia y pregunta pendiente; no cambies la regla por tu cuenta. Las reglas pueden variar por tipo de mercado (tiros, faltas, tarjetas, goleador), así que guarda el texto por mercado cuando exista.
5. Tests: jugador estable con 8 partidos como extremo, 7 titular → `ESTABLE`; jugador con posiciones mezcladas (3 de central, 3 de centrocampista) → `ROTA`; 3 partidos de historial → `DESCONOCIDO`; lesionado → `NO_DISPONIBLE`; `p_model_cond` no se multiplica por `p_start_est` (p. ej. `p_start_est = 0,8` → `p_void_est = 0,2` y `p_model_cond` intacto); `void_rule = "ANULA_SI_NO_TITULAR"`; mismo input, mismo output.
6. Criterio: tests OK; `PROPS_EXPLORATORY_ONLY` sigue en `True` (test de regresión); `quant_policy` y stake de props siguen en 0. Commit.

### PASO 5 — Informe de sensatez de los prefinalistas
Archivos: `tools/prefinalist_sanity_report.py` (nuevo), test.
1. `--packet-dir <ruta>` (solo lectura) escribe `revision_prefinalistas.md` y `.json` en esa carpeta. Para cada candidato de `prefinalistas_quant_auto.json` y de `prefinalistas_provisionales.json` (candidatos, props exploratorios y en vigilancia, si existen): partido, mercado, selección, cuota, `p_model_raw`, `p_model`, `p_market_fair`, divergencia en pp, EV, EV conservador, n bruta y efectiva, `calibration_level`, `blocking_reasons`, `lineup_status`, `lineup_risk` y, para props, el perfil de rol y `void_rule`.
2. Banderas informativas (no bloquean ni cambian stake). Los cortes son constantes con nombre:
   - `EV_SOSPECHOSO`: EV > 0,20 (un EV tan alto frente a un mercado eficiente suele indicar error del modelo o dato malo).
   - `DIVERGENCIA_ALTA`: |p_model − p_market_fair| > 10 pp.
   - `CUOTA_BAJA`: cuota < 1,30.
   - `MUESTRA_CHICA`: n efectiva < 10.
   - `SIN_DEVIG`: sin `p_market_fair`.
   - `CORRELACION`: ≥ 2 candidatos en el mismo partido y eje de correlación.
   - `SESGO_MODELO_FAVORECE_SELECCION`: la selección es empate, visitante, under o BTTS sí, donde el modelo sobrestimó en la validación (tabla de la sección B). Recuerda en el informe que el EV de esas selecciones puede estar inflado.
   - `MERCADO_VISTO_UNA_VEZ`: la selección aparece en una sola captura de `bwin_quotes` (si 0(d) lo permite).
   - `FAMILIA_SIN_MODELO`: la opción es de una familia sin modelo (solo informativa; se registra, no se apuesta).
   - `PROP_ROL_VARIABLE`, `PROP_ROL_INESTABLE`: perfil `ROTA` o `INESTABLE` del Paso 4B.
   - `PROP_SIN_AJUSTE_RIVAL`: el prop se evaluó sin factores del rival (Paso 4B.3).
   - `PROP_ANULACION_NO_VERIFICADA`: el catálogo no trae el texto de reglas, o este no confirma la regla de anulación que dio el usuario.
3. Cabecera del informe: nº de opciones evaluadas por familia (del inventario del Paso 1B), nº autorizadas, nº de candidatos, distribución de bloqueos más frecuentes, y una línea por candidato con sus banderas. Añade una sección "Cómo leer esto" de 5 líneas.
4. Tests con un paquete sintético: un candidato limpio, uno con EV 0,35, uno sin devig, dos correlacionados, un prop estable sin ajuste rival, un prop con rol variable.
5. Verificación real: córrelo sobre los dos paquetes del 2026-12-03 (aunque tengan 0 prefinalistas) y pega la cabecera.
6. Criterio: tests OK, no modifica ningún artefacto existente. Commit.

### PASO 6 — Runbook para ejecutar esta noche (lo ejecuta el usuario)
Archivo: `docs/RUNBOOK_FLUJO_ANTICIPADO.md` (commit solo de este archivo).
1. Con los comandos reales hallados en el Paso 0 (no inventes flags), escribe:
   - **A. Antes de empezar:** copia de seguridad del ledger (`tools/backup_ledger.py` si existe) y comprobación de que `config/.env` está cargado (sin leerlo tú).
   - **B. Smoke test del scraper (1 partido):** scrapear el mismo partido sin y con `--exhaustive`, correr `scrape_coverage_audit.py` sobre ambos y comparar `capture_stats`. Criterio de paso: con `--exhaustive` hay ≥ los mercados del modo normal (incluidas las pestañas de tiros, estadísticas y jugadores si el partido las ofrece) y `truncated` es `false`. Si no, no seguir con `--exhaustive` activado y avisar.
   - **C. Plan del horizonte:** `horizon_scan.py --plan-only --start-date <mañana> --max-days 3`, revisar la estimación de llamadas a API y luego `--execute --confirm-external`.
   - **D. Tras `prepare`:** ingesta al ledger de las observaciones del lote, `market_family_inventory.py` (comprobar que no hay familias en `SIN_CLASIFICAR`), `prefinalist_sanity_report.py`, y lectura de `revision_prefinalistas.md`, incluida la sección de props exploratorios y en vigilancia.
   - **E. Criterios para decidir si un prefinalista "tiene sentido":** (i) sin `EV_SOSPECHOSO`; (ii) devig verificable; (iii) n efectiva ≥ 10; (iv) no contradice el sesgo conocido salvo que la divergencia sea pequeña; (v) `lineup_risk` BAJO o MEDIO; (vi) la cuota existe en más de una captura. Para props: perfil `ESTABLE` (si el jugador no es titular, la selección se anula, así que no pierdes el stake; el riesgo es que cambie de posición o salga pronto) y, si falta el ajuste por rival, tratarlos solo como observación. Si ninguno cumple, no se apuesta y el lote igualmente queda registrado.
   - **F. Recapturas** a T-24 h, T-12 h y T-3 h si existe el comando de solo cuotas (0(f)); si no, solo la de T-75.
   - **G. Mañana a T-75:** `hour-batch-refresh` con XI real (los props `ROTA`, `INESTABLE` y `DESCONOCIDO` se reevalúan aquí), cierre del LLM con veto monótono, y `hour-batch-settle` después del partido. Recuerda que el stake provisional se revisa con el XI oficial.
   - **H. Si algo falla:** qué archivo mirar (`capture_stats`, `horizon_summary`, `inventario_familias`, `revision_prefinalistas`).
2. Máx. ~130 líneas. Español. Comandos en bloques de código copiables.
3. Criterio: el runbook existe y cada comando que cita existe en el repo (compruébalo con `--help` solo cuando el comando no haga red; si hay duda, anótalo en el runbook como "verificar"). Commit.

### PASO 7 — Verificación final
1. Suite completa frente a la línea base (sin regresiones).
2. Sobre `/tmp/ledger_prueba.sqlite` y los dos paquetes del 2026-12-03: `scrape_coverage_audit`, `market_family_inventory`, `lifecycle-report` y `prefinalist_sanity_report`. Pega los resultados.
3. `git status --short`: lista lo que quedó sin commitear y por qué.
4. Escribe el REPORTE FINAL.

---

## D. Fuera de alcance
- Otras casas de apuestas y comparación entre casas.
- Cambiar umbrales, Kelly, EV mínimo, exposición, `distributions.py`.
- **Reactivar props con stake** (`PROPS_EXPLORATORY_ONLY`): decisión del usuario cuando haya evidencia en el ledger.
- Construir modelos nuevos para familias sin modelo, o el ajuste por rival de los props si no existe (solo se señala).
- Liquidación paper de props de jugador (queda como pregunta pendiente).
- Automatizar la investigación con Gemini/Grok/Perplexity.
- Nuevos artefactos de calibración o activar el factor de sesgo local.
- Cualquier llamada de red o ejecución real del scraper o de API-Football (la hace el usuario con el runbook).
- Crear un comando de solo cuotas si no existe (pregunta pendiente).

## E. Entrega final
Al terminar, escribe en `docs/PLAN_PROGRESO_ANTICIPADO.md` y responde en el chat con:
1. Tabla `PASO | ESTADO | commit | nota`.
2. Línea de tests: antes/después (tests, failures, errors).
3. Hallazgos del Paso 0 que cambien algo para esta noche (¿`prepare` acepta D+1?, ¿topes reales en el scraper?, ¿cuántas capturas por partido hay?, ¿`prepare` exige XI?).
4. Inventario de familias de los lotes del 2026-12-03: cuántas familias hay, cuántas tienen modelo, devig y liquidación, y qué listas cerradas se encontraron y qué se hizo con cada una.
5. Resultado de la auditoría de cobertura sobre los lotes del 2026-12-03.
6. Props: cómo se evalúan hoy (¿exigían titular confirmado?, ¿usan ajuste por rival?, ¿qué dice la regla de anulación?).
7. Preguntas pendientes para el usuario (factor de stake provisional, riesgo MEDIO, comando de solo cuotas, discrepancias entre el texto de reglas de Bwin y la regla de anulación dada por el usuario, ajuste por rival, liquidación de props, cualquier paso BLOQUEADO).
8. Archivos con cambios sin commitear y el motivo.
9. **Las 5 líneas exactas que el usuario debe ejecutar ahora** (primer bloque del runbook).
