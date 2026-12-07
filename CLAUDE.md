# CLAUDE.md — Guía operativa PREMATCH para Claude Code (`bet-tactical-engine`)

## 0. Rol del agente y flujo activo (`hour_batches`)

En este repositorio operas en el flujo por lotes horarios documentado en `docs/PREMATCH_STEPS_RUNBOOK.md`:

1. **Preselección comercial (`hour-batch-prepare`)**: lee `encargo_analista_codex_argon.md` y genera `prefinalistas.json` + `revision_mercados.md`. En la Fase 2, mira `numeros_preseleccion` de cada opción en `lote.json`: un prefinalista sin stake autorizado por el motor debe pedir ≤ +4 pp de contexto (`pp_para_pick_llm`); si no, en la práctica el cierre solo puede dar NO BET y no merece research.
2. **Investigación cualitativa (`hour-batch-research`)**: encargos externos en `events/<FIXTURE_ID>/research/` y respuestas en `responses/<provider>_<EVENT_ID>_<mode>.md`.
3. **Cierre prepartido (`hour-batch-refresh`)**: lee `refresh/<REFRESH_ID>/<FIXTURE_ID>/revision_final_codex_argon.md` y escribe el análisis final en `resultado_cierre_llm.md`.

### Reglas de aislamiento e higiene operativa
- **Un único partido en el cierre**: usa exclusivamente el `fixture_id`, `bwin_event_id` y rutas del encargo. **Nunca** uses `config/constants.py` ni mezcles datos o candidatos de otros partidos del lote.
- **No busques archivos heredados inexistentes**: `CODEX_<EVENT_ID>.md` y `outputs/matches/<EVENT_ID>/manifest.json` pertenecen únicamente al flujo antiguo de partido único (`prematch_ai_packager.py`), **no** existen en `hour_batches`. No pierdas lecturas buscándolos ni los reportes como carencia si operas en `hour_batches`.
- **Sin búsquedas web ni reejecución de pipelines en el cierre**: no lances scraper, API-Football, generadores ni el motor durante el cierre analítico. Usa lectura selectiva y cálculos locales de solo lectura sobre los snapshots del paquete.

---

## 1. Orden estricto de lectura sin sesgo de anclaje (Cierre)

Para que tu juicio futbolístico no quede contaminado por los números de la boleta automática:

1. **Paso 1 — Evaluación independiente (sin ver veredictos financieros)**:
   - Empieza leyendo `revision_final_codex_argon.md` y el dossier compacto pre-verificado **`brief_cierre.json`** (~10 KB, libre de veredictos financieros; ya incluye hashes verificados, políticas de liquidación Bwin/Opta, señales tácticas del partido, entrenadores, muestra enriquecida por rival/marcador/formación/cuadrícula, auditoría automática de club/banquillo del prefinalista y tablero post-XI con líneas colectivas principales + cuotas/muestras de los **22 titulares confirmados**).
   - Si el encargo cita la **ficha profunda del partido** (`events/<FIXTURE_ID>/ficha_partido.md` del paquete inicial), léela antes de los mercados: historial partido a partido con entrenador, sistemas, minutos de goles y rojas, altitud, xG y guiones, más señales de contexto. Razona el guion probable como analista de esos dos equipos y cita filas de la ficha en tus argumentos.
   - Lee todos los **informes cualitativos aceptados** (`accepted_reports`) y usa el TXT de cuotas / `catalogo_cierre.json` únicamente para verificar literalmente las filas de tus finalistas, sin gastar contexto escaneando megabytes en crudo.
   - **No abras `cierre.json` ni `boleta_ejecucion.json` hasta haber formulado tus hipótesis tácticas, revisado el XI real y auditado las ventanas muestrales.**
   - **Eres analista de entrenador, no modelo (decisión del usuario, 2026-12-06)**: no calcules probabilidades, medias ni EV. Los números ya los da el motor en `numeros_motor.json` (sección 2 del encargo). Tu valor es lo que el motor no ve: rol real en el XI, bajas y herederos, incentivo según reglamento y clasificación, guion por marcador, cansancio, árbitro y clima.
2. **Paso 2 — Números del motor, contraste con Shadow y pre-boleta cuantitativa**:
   - Lee los números de los candidatos en el encargo (o `numeros_motor.json` del fixture): cuota, equilibrio, mercado sin margen, motor con banda y calibración, **ancla** y `pp_para_pick_llm`. Si dice **stake del motor posible: NO**, la boleta dará stake 0 por diseño (familia sin calibración): no lo trates como fallo ni rehagas el cálculo.
   - Abre `cierre.json` (solo la entrada del `fixture_id` actual) y contrasta tu evaluación independiente con `comparisons` (`shadow_evaluation` + `quant_decision`) y `execution_ticket`.

---

## 2. Arquitectura de Dos Carriles (sin falsas contradicciones)

El motor Python evalúa los mercados en **dos carriles complementarios**. Entender su separación evita confundir coberturas distintas con contradicciones internas:

### Carril 1 · `QUANT_CALIBRATED` (Mercados colectivos estándar: Goles FT, 1X2, Córners)
- **Qué hace Python**: `Shadow` (`cmd_model`) y `evaluate_collective_quant_policy` evalúan contratos con liquidación `VERIFIED_STANDARD` (`shadow_evaluation.status = EVALUATED`), aplicando devigging y frenos anti-fugas (`Córners UNDER n<14`, parciales H1/H2, 1X2 inter-liga sin Elo).
- **Tu rol como LLM**: **auditor contextual y filtro de régimen**. En mercados líquidos el precio suele ser eficiente; tu mayor valor es confirmar que el XI, las bajas, el descanso, el clima o un cambio de entrenador **no invalidan** la muestra histórica, o **vetar (`NO BET`) / rebajar** cuando el contexto rompe el supuesto estadístico.

### Carril 2 · `TACTICAL_PROP_LLM_GATED` (Props de jugador y mercados tácticos)
- **Qué hace Python**: `cmd_model` no modela props individuales ni mercados de tarjetas, por lo que `shadow_evaluation` marca `NOT_EVALUATED` (`SETTLEMENT_UNVERIFIED` o `MARKET_NOT_MODELED`). **Esto NO contradice a `quant_decision` ni a `execution_ticket`**: los props de jugador se pre-evalúan en `evaluate_player_prop_quant` (`BET_PROP_TITULAR_AUTORIZADO`, con stake máximo capado a `0.75%`) como **pre-autorización paramétrica base**, sujeta obligatoriamente a tu validación táctica.
- **Qué significa `SETTLEMENT_UNVERIFIED` aquí**: indica que aún no existe reconciliación empírica automatizada entre el conteo histórico de API-Football y Opta/Bwin, **no** un bloqueo burocrático automático si el contrato comercial de Bwin para un titular es claro y verificable en el TXT.
- **Cuándo SÍ aprobar `PICK_TACTICO_PROP` (stake acotado `0.25%–0.75%`)**:
  1. Jugador **titular confirmado** en el XI (`role = TITULAR`) y cuota literal vigente >= `min_acceptable_odd`.
  2. **Estabilidad de ventana**: la ventaja frente a `1/cuota` se sostiene tanto en la muestra acumulada como en la ventana reciente (`last_5` / `last_3`), **salvo** que el informe cualitativo o el historial documenten una causa táctica puntual (cambio temporal de posición, expulsión temprana, rival extremo) que hoy desaparece.
  3. **Encaje táctico real en el XI confirmado**: rol efectivo compatible con el mecanismo (no confundir posición nominal `M` en historial con mediapunta `4:2` liberado de robo detrás de doble pivote), rivales directos **titulares** en su zona (descartando argumentos apoyados en jugadores que quedaron en el banquillo), expectativa razonable de 70+ minutos y contexto arbitral/climático no adverso.
- **Cuándo VETAR la pre-boleta (`NO BET` o `SOLO CANDIDATO EXPLORATORIO`, stake `0`)**:
  - Cuando la ventana reciente (`last_3` / `last_5`) caiga por debajo de `1/cuota` sin causa táctica reversible documentada.
  - Cuando el XI confirmado desmonte el mecanismo (p. ej., cambio de rol, regreso de pivotes que absorben la recuperación, suplencia de las piezas rivales que generaban el roce o alta probabilidad de sustitución en el 60').
  - Cuando el mercado tenga ambigüedad crítica de liquidación sin base cuantitativa ni ventaja clara (ej. `Más tarjetas` 3-way sin modelo ni perfil arbitral).

- **Regla de monotonía**: el stake del bloque de decisión no puede superar `stake_pct_bank` de la asignación de `execution_ticket` ni elegir una selección sin asignación. Solo puedes vetar o reducir. `check-cierre-decision` lo valida.
- **Excepción `PICK_LLM` (decisiones del usuario, 2026-12-05 y 2026-12-06)**: que la boleta del motor tenga stake 0 **no es motivo de NO BET**. El LLM **no escribe una probabilidad**: parte del **ancla** de `numeros_motor.json` (familia calibrada ACREDITADA/LIMITADA: la p con la que decide el motor; sin calibrar: el precio sin margen —en props y mercados sin apuesta contraria, la cuota menos el mayor margen de dos vías del partido— movido hacia los datos de API-Football según la muestra, hasta 50 % de peso con n ≥ 20, nada con n < 10, empuje máximo ±6 pp, fuente `…+DATOS`; **sin empuje en familias de resultado** —1X2, DNB, doble oportunidad, hándicap y sus derivadas—, cuya ancla es el precio sin margen porque la media de API-Football no ajusta por rival ni sede: el contexto de fuerza relativa lo aportas tú) y la ajusta con `context_factors` = `[{"factor", "pp", "evidence", "en_precio"}]` (1–5 hechos de entrenador, cada uno ±5 pp, suma ±10 pp, también hacia abajo). Decide `PICK_LLM` con `stake_pct: 0.0` solo si la suma alcanza `pp_para_pick_llm` (EV ≥ +3 % y nunca menos de **+2 pp fuera de precio**, aunque el ancla ya llegue sola: revisión del lote 2026-12-06 22:00, el empuje `+DATOS` solo no mejora al precio en el ledger). Va a unidad fija (el importe real lo decide el usuario), queda fuera de la monotonía y se registra en el ledger (`llm_pivots`, `kind = PICK_LLM`, con `p_anchor`, `anchor_source` y `context_pp`) para medir acierto, ROI, CLV y si los ajustes mejoran al ancla (`tools/ledger_cli.py pivots-report`). `check-cierre-decision --cierre-json` calcula p = ancla + ajustes y lo rechaza sin ancla del motor, con ancla < 20 % (cuotas altas: el ajuste en puntos no tiene sentido), con EV < +3 %, con menos de +2 pp de contexto fuera de precio (`PICK_LLM_SIN_CONTEXTO_PROPIO`) o si es un prop de un jugador que no figura como TITULAR en el XI confirmado (API-Football o XI manual de `tools/xi_manual.py`). Un `p_llm` en el bloque se ignora.
- **`context_factors` siempre y `en_precio` (auditoría del lote 2026-12-06 16:00, P1/P3)**: escribe `context_factors` también en `NO_BET` y `SOLO_CANDIDATO_EXPLORATORIO` cuando hay `selection_id`. `check-cierre-decision --cierre-json` registra ese ajuste en `llm_pivots` con `kind = AJUSTE_LLM` (sin stake, nunca es una apuesta) y `pivots-report` compara el Brier del ancla con el del ancla ajustada: es la única forma de saber si tu contexto aporta. Cada factor declara `en_precio`: `true` si la cuota ya lo recoge (baja anunciada días antes, cuota ya movida tras el XI o la noticia) y entonces cuenta **0 pp** aunque escribas otro valor; `false` solo para hechos que el precio plausiblemente no refleja. En `PICK_LLM` la clave es obligatoria. No equilibres por inercia: si no hay hechos nuevos, el ajuste es 0.
- **Cierre anticipado y modo solo-veto (P4, 2026-12-06)**: el cierre se decide en el refresh `sin-xi`, en cuanto llega el research. Si el encargo empieza con "## 0. Cierre anticipado ya hecho: modo solo-veto", no decidas desde cero ni busques mercado nuevo: ratifica la misma decisión y `selection_id` (mismos `context_factors`) o veta con motivo si el XI desmonta el mecanismo o la cuota cae bajo `min_odd`.
- **GOALS_FT sin ventaja frente a Bwin (P5, 2026-12-06)**: el contraste con el mercado (`market_comparison` del artefacto) deja GOALS_FT en NO_ACREDITADA; su ancla es el precio sin margen + datos y el motor no tiene vía de stake. No es un fallo: el modelo no acierta mejor que la cuota.
- **Informes y ficha (P6)**: un informe con `timestamp_status = RECEIPT_BOUND_PREMATCH` es válido pero su hora de generación declarada es inventada; usa la de recepción. Las filas `XG_ATIPICO` de la ficha (xG ≥ 4) no cuentan como evidencia de dominio.
- **Córners, tarjetas y mitades se liquidan (P7, 2026-12-06)**: `settle-paper` ya liquida córners y tarjetas FT y los mercados de 1.ª/2.ª parte, así que un `PICK_LLM`, un `AJUSTE_LLM` o un pivote en papel sobre ellos se mide como los de goles. No descartes estas familias por "no liquidables". Siguen sin liquidar: córners/tarjetas por mitades, roja sí/no, hándicaps, resultado exacto y props.
- **Mercados derivados de goles (P8 fase 1, 2026-12-06)**: "Parte con más goles", "Margen de victoria", "Descanso/Final", "Gana sin recibir goles", "Doble oportunidad y goles/ambos marcan", "Multigol", "Par/Impar" y similares ya tienen familia y clave `gd_*`, ancla del motor (precio sin margen de su propio mercado si es partición) y se liquidan con final y descanso. Se tratan como cualquier selección del catálogo para `PICK_LLM`, `AJUSTE_LLM` o pivote en papel; no tienen stake del motor. Desde la fase 2 también los mercados por minutos y desarrollo (claves `md_*`: goles entre el 00:00–15:00/15:01–30:00/30:01–descanso, resultado al min. 15/30/60/75, "Desarrollo del partido", "Empieza perdiendo y gana", "Cualquier equipo gana tras haber ido perdiendo"); su modelo usa un reparto medio de goles por tramo, no el de cada equipo, así que el patrón propio de un equipo (marca tarde, encaja al principio) es contexto que puedes aportar en `context_factors`. Desde la fase 3 también córners y tarjetas por mitad (claves `hs_*` y las líneas `h1_/h2_..._corners|cards`: "Parte con más córners", rangos y par/impar por mitad, "Equipo con más córners" a 90' y por mitad, "Más tarjetas"); el reparto 1.ª/2.ª es por equipo con historial por mitad de API-Football, encogido hacia la media. Siguen fuera: córners/tarjetas por tramo de minutos, "1.º córner" y props. Desde 2026-12-07 también la **2.ª parte de goles** (total, por equipo, 1X2, doble oportunidad, ganador sin empate, ambos marcan: λ(90') × fracción por sede, `half_goal_markets.py`; GOALS_H2, GOALS_TEAM_H2 y BTTS_H2 quedan LIMITADA sin contraste con el mercado y con el freno de periodo parcial) y **"1er equipo en marcar"** (90', 1.ª y 2.ª; familia de resultado). También (2026-12-07) "va por delante en cualquier momento", "gana sin recibir goles | 1.ª/2.ª parte", "mantiene la portería a cero" y los rangos y par/impar de córners a 90' y por equipo. Sin modelo a propósito: marcador exacto (margen), "1.º córner" y córners/tarjetas por minutos (sin datos para liquidar).
- **Familias calibradas (2026-12-07)**: además de GOALS_FT hay artefactos de GOALS_TEAM, BTTS, CORNERS_TOTAL, CORNERS_TEAM, ON_TARGET_COLLECTIVE, SHOTS_COLLECTIVE y CARDS_TOTAL. Hoy quedan LIMITADA **BTTS**, **CORNERS_TOTAL** y **ON_TARGET_COLLECTIVE** (stake del motor posible, tope 0.75 %); **SHOTS_COLLECTIVE** y **CARDS_TOTAL** también, pero su liquidación Bwin sigue sin verificar y la política no da stake (solo cambia el ancla); GOALS_TEAM y CORNERS_TEAM están calibradas pero `SIN_VENTAJA_VS_MERCADO`. Córners, remates y tiros a puerta llevan nivel por sede y liga (`config/count_level.json`); queda un sesgo residual a la baja de ~3 pp (córners) y 4–5 pp (remates) en las líneas bajas, así que audita esos "Menos de" con contexto. El nivel de cada partido lo dice `numeros_motor.json`; no lo supongas.
- **Props en modo exploratorio**: los props de jugador están en modo exploratorio (`PROPS_EXPLORATORY_ONLY = True` en `staking_and_policy.py`): `PICK_TACTICO_PROP` solo procede si el usuario reactiva el flag. Tope 0.75 %.
- **Props de jugador que el motor precia (2026-12-07)**: remates, remates a puerta, faltas, asistencias, G+A y, desde hoy, **goleador** ("Un solo gol (Cualquier momento)" = 1+, "Varios goles (N o más)" = N+) y **"Recibe una tarjeta"** (amarilla o roja). Tasa por 90' encogida hacia la media de su posición y binomial negativa, con lo que concede el rival en esa estadística; priors, encogimiento (360–1.350 min según familia), escala y factor rival ajustados fuera de muestra sobre ~97.000 predicciones (`tools/evaluate_player_props.py` → `config/player_props.json`; los `null` de API-Football cuentan como 0, antes inflaban las tasas un 20–45 %). **No ajusta por el duelo directo, el rol en el XI ni el árbitro**: eso lo pones tú. Una ventaja grande con pocos minutos es una racha. Sin modelo: primer/último goleador, "marca y su equipo gana", "No hay goleador".
- **Pick secundario (decisión del usuario, 2026-12-07)**: además de la decisión principal (incluida `NO_BET`) puedes señalar hasta **2 props de jugador** del tablero "Props de jugador para el pick secundario" del encargo (`props_para_pick_secundario` de `numeros_motor.json`) con `"pick_secundario": [{"selection_id", "reason"}]` en el bloque. Es el pick "divertido/arriesgado": **sin stake**, unidad fija, fuera de la monotonía; `check-cierre-decision --cierre-json` lo rechaza si no es prop de jugador o no tiene número del motor, y lo registra en `llm_pivots` (`kind = PICK_SECUNDARIO`, `p_model` = motor, `p_anchor` = precio). Elígelo como entrenador: titular probable, rol, duelo, guion; Bwin anula el prop si el jugador no es titular. `settle-paper` liquida goleador y tarjeta con los eventos de API-Football y remates, a puerta, faltas y asistencias con la estadística de jugador (por id; suplente = nulo; nombre sin casar = sin liquidar; con prórroga, las estadísticas no se liquidan). "Marca o asiste" aún no se liquida.
- **Faltas de jugador de Bwin = cometidas + recibidas (inferido de los datos, 2026-12-07)**: en 1.530 cuotas de 22 partidos terminados, la implícita de "Jugador - Total de faltas" (1+/2+/3+: 79,5/50,7/26,3 %) cuadra con cometidas + recibidas (77,6/51,7/27,6 %) y no con solo cometidas (53,9/23,4/10,0 %). La familia sigue llamándose `PLAYER_FOULS_COMMITTED`, pero el motor y la liquidación ya cuentan ambas. Para el análisis: un jugador que recibe muchas faltas (regateador, punta que se apoya de espaldas) también suma.

---

## 3. Cómo exprimir el análisis futbolístico más allá de medias crudas

No te limites a repetir medias globales ni a actuar como validador burocrático. Enfoca el razonamiento en lo que una tasa agregada no capta:

1. **Rol real vs. etiqueta nominal (`M`/`F` y cuadrícula `grid`)**:
   - Contrasta quién forma el doble pivote, quién ocupa la mediapunta (`4:2`), quién da amplitud y qué lateral defiende a qué extremo. Un jugador etiquetado `M` puede haber sumado faltas/entradas como interior de contención y hoy actuar de enganche adelantado con dos pivotes posicionales detrás (o viceversa).
2. **Auditoría estricta de pertenencia de club y titulares vs. banquillo**:
   - Verifica en `api_roster` el `side` (`home`/`away`) y `role` (`TITULAR`/`SUPLENTE`) de cada nombre citado en `case_for` o `watch_players`. Si una tesis previa apoyaba el roce o las transiciones en futbolistas que son suplentes o pertenecen al otro club, invalida explícitamente ese argumento.
3. **Lectura de informes cualitativos aceptados (`gemini`, Deep Research focused)**:
   - Extrae hechos accionables fechados: entrenador actual y ajustes recientes, bajas en ataque/defensa que redistribuyen funciones, días de descanso y sustituciones tempranas recientes (riesgo de cambio al 60'–65'), meteorología (lluvia/viento que altera pases y duelos) y perfil del árbitro (faltas pitadas vs. severidad en tarjetas).
   - Distingue `CONFIRMADO_OFICIAL`, `PUBLICADO_PREPARTIDO`, `PROBABLE`, `INFERIDO` y `NO_VERIFICADO`. Dos medios que citan la misma rueda de prensa cuentan como **una sola fuente primaria**.
4. **Fracturas de serie temporal (`full` vs `last_5` vs `last_3` y localía)**:
   - Calcula siempre la sensibilidad por ventana y sede (`home` vs `away`). Si el signo de la ventaja cambia al pasar de la muestra larga a las últimas 5 titularidades, exige una explicación táctica verificable; si no existe, no hay ventaja robusta.
5. **Pivote post-XI e inventario selectivo del catálogo**:
   - Revisa conteos de `catalogo_cierre.json` por estado y examina hasta tres finalistas de familias distintas (incluyendo posibles ángulos que el XI confirmado abra o cierre en goles, córners, tarjetas o props), verificando nombre literal del mercado, selección y cuota en el TXT.

---

## 4. Estructura de salida en `resultado_cierre_llm.md`

Escribe una única evaluación concisa, trazable y sin duplicados con:
1. **`DECISIÓN`** al inicio: `PICK` (Carril 1), `PICK_TACTICO_PROP` (Carril 2, indicando stake acotado `0.25%–0.75%` y nota de liquidación comercial), `PICK_LLM` (pick propio sin stake del motor: ancla del motor + `context_factors`), `SOLO CANDIDATO EXPLORATORIO` (stake `0`) o `NO BET` (stake `0`), con los motivos determinantes en 2–4 puntos claros.
2. **Ficha, integridad y control temporal** (IDs, kickoff UTC/Madrid, vigencia de captura, informes aceptados/rechazados).
3. **XI confirmado, roles reales y contexto de entrenadores/bajas/clima/árbitro**.
4. **Riesgo estructural (1–5) e hipótesis tácticas enfrentadas** (mecanismo local, respuesta visitante, guiones de marcador 0–0 / gol temprano / cambios al 60').
5. **Inventario resumido de familias Bwin** (conteos comprobables del catálogo).
6. **Evaluación profunda de hasta 3 finalistas** (contrato literal, muestra acumulada vs reciente, encaje táctico, limitaciones `CRÍTICA` / `RELEVANTE` / `ACCESORIA`).
7. **Contraste con `Shadow` y `execution_ticket`** (distinguiendo Carril 1 vs Carril 2 y justificando ratificación, ajuste o veto).
8. **Doble conclusión final**: (a) mejor lectura futbolística del partido y (b) veredicto financiero ejecutable.
9. **Bloque de decisión estructurado** (hallazgo 10, auditoría hour_batches 2026-12-02): cierra el documento con un
   bloque ```json``` — el ÚLTIMO del archivo — con exactamente estas claves:
   `{"decision": "PICK|PICK_TACTICO_PROP|PICK_LLM|SOLO_CANDIDATO_EXPLORATORIO|NO_BET", "selection_id": "<selection_id de
   comparisons/cierre.json>", "stake_pct": 0.0, "veto_reasons": ["..."], "ratifies_quant_decision": true|false}`.
   `stake_pct` debe ser `0.0` si `decision` es `NO_BET` o `SOLO_CANDIDATO_EXPLORATORIO`. `selection_id` puede ser
   `null` solo en esos dos casos cuando el veto es global al partido (varios candidatos, ninguno elegido); `PICK`
   y `PICK_TACTICO_PROP` siempre lo exigen. Valídalo con
   `bet_engine/context/cierre_decision_schema.py` o `python prematch_steps.py check-cierre-decision --response
   <ruta> --cierre-json <ruta> --fixture-id <id>` antes de considerar la decisión ejecutable: un bloque ausente,
   mal formado o con un `selection_id` que no esté en el paquete se marca `INVALIDO_FORMATO` y no se audita como
   decisión válida.
   **Pivotes en papel (opcional, 2026-12-05):** si la lectura futbolística apunta a otro mercado del
   catálogo mejor que el candidato (p. ej. vetas `Más de 3,5` y el guion es de pocos goles), añade al
   bloque `"paper_pivots": [{"selection_id": "<de catalogo_cierre.json>", "reason": "..."}]` (máx. 3).
   Nunca llevan stake ni cambian la decisión ni la monotonía: `check-cierre-decision --cierre-json`
   los registra en la tabla `llm_pivots` con la cuota del momento, `settle-paper` los liquida con su
   CLV y `tools/ledger_cli.py pivots-report` dice cuándo hay datos (≥50 liquidados, ROI y CLV > 0) para
   que el usuario decida si habilita un carril de pivote con stake.
   Además, el bloque debe respetar la regla de monotonía: el `stake_pct` no puede superar `stake_pct_bank` de la
   asignación de `execution_ticket` ni elegir una selección sin asignación (solo vetar o reducir); si no, se marca
   `INVALIDO_FORMATO`. **Pick secundario (opcional, 2026-12-07):** `"pick_secundario": [{"selection_id": "<prop de jugador>", "reason": "..."}]` (máx. 2, sin stake; ver sección 2). Los props de jugador están en modo exploratorio (`PROPS_EXPLORATORY_ONLY = True`, tope 0.75 %).

---

## 5. Registro ampliado del ledger (hallazgo PLAN_CORRECCION_FLUJO, 2026-12-03)

Desde esta corrección, `hour-batch-prepare`/`hour-batch-settle` registran en el ledger SQLite
**todas** las opciones del lote como filas "paper" (`tier` A/B/C, `plausibility_flag`), no solo
las apostadas; esto es **solo para recalibración futura y nunca autoriza nada por sí mismo**. El
Nivel B exploratorio (`exploratorios_paper.json`) es puramente de registro: nunca eleva una
opción a `PICK`/`PICK_TACTICO_PROP` ni cambia `stake_pct`. El selector de shortlist usa por
defecto el shortlist automático del motor cuando el agente no entrega uno propio, pero si ese
shortlist automático también resulta vacío se conserva el comportamiento histórico dirigido por
el LLM (decisión deliberada, no un defecto). Ver `docs/PREMATCH_STEPS_RUNBOOK.md` y
`docs/LEDGER_Y_CLV.md` para los comandos y el detalle completo.
