# AUDITORÍA DEL CEREBRO ANALÍTICO — BET TACTICAL ENGINE

**Fecha de auditoría:** 30–31 de diciembre de 2026  
**Alcance:** 142 lotes (`packet_id`), 301 encuentros analizados, 412 candidatos de preselección (`shortlist_candidates`), 196 decisiones de cierre (`llm_decisions`), 556 picks/pivotes (`llm_pivots`), 30 apuestas reales ejecutadas (`placed_bets`) y 525.841 observaciones cuantitativas en `outputs/ledger/ledger.sqlite` (224.664 liquidadas con `p_model_raw`; 145.077 emparejadas con `p_market_fair_open`).  
**Modo:** Auditoría estrictamente analítica e independiente (cero modificaciones de código, prompts, parámetros o base de datos).

> [!IMPORTANT]
> ### FE DE ERRATAS Y REVISIÓN METODOLÓGICA (2026-12-31)
> Tras una revisión crítica independiente sobre código, base de datos y potencia estadística, **se corrigen y rebajan las siguientes conclusiones de este informe** (el bloque **P0** completo NO debe aplicarse en paquete; el parche pequeño de mercados sin empuje ya está aplicado en el motor y el resto pasa a medición prospectiva en papel):
>
> 1. **Falso «fuera de muestra» (`>= 21-dic`) y sobreajuste en el corte `1,35`:** Los cortes (`cuota <= 1,35`, `context_pp > +2,0 pp`) y la penalización `-0,04` a `<= 1,35` en el ranking propuesto se definieron tras observar toda la muestra de 130 picks. Por tanto, el tramo `>= 21-dic` no constituye validación *out-of-sample*. Además, el corte en `1,35` es frágil (hasta `1,34` se pierden `-2,49 u`; con los 6 picks a `1,35` pasa a `-5,79 u`; los 5 picks a `1,36` ganaron todos) y una simulación por permutación encuentra una zona igual o mejor que `+7,74 %` en el `32 %` de las veces por azar. Sin el castigo ad-hoc a `<= 1,35`, «EV conservador» en `>= 21-dic` pasa de `+0,31 u` a `-2,68 u` (`n = 11` lotes).
> 2. **Cuatro errores de lectura de código:**
>    - `WIN_EITHER_HALF` (`1.087` obs) **no es un typo** de `TEAM_WIN_A_HALF` (`404` obs), sino un mercado distinto que debe conservarse protegido al añadir `TEAM_WIN_A_HALF`.
>    - `WIN_TO_NIL` y `LEADS_AT_ANY_TIME` (erróneamente escrito `LEAD_ANYTIME`) **ya estaban protegidos** en `RESULT_FAMILIES` (`engine_numbers.py`).
>    - `PLAYER_SHOTS`, `PLAYER_FOULS_COMMITTED` y `PLAYER_TACKLES` **ya estaban bloqueados** para `RESPALDO` desde el 29-dic (`PAPER_ONLY_PROPS` en `backup_pick.py`); `PLAYER_ON_TARGET` sigue permitido por decisión explícita del usuario, no por agujero de código.
>    - `distributions.py` ya aplica `recalibrate_goal_rate` (`level`/`stretch`) a los goles tras la línea 616 (dato omitido en el texto original).
> 3. **Sesgo de tasa base en «Veto asimétrico» y en la clasificación A/B/C/D:** El patrón «vetar X y elegir un primo X'» no se midió sobre victorias: en un recuento aproximado completo suma `20` ganados y `9` perdidos (`69 %`), prácticamente igual al `70 %` general. Igualmente, los rasgos usados para etiquetar derrotas como causa **A** (cuota corta, margen o `+pp`) aparecen en el `~80 %` de las victorias, lo que introduce sesgo retrospectivo en la distribución A/B/C/D.
> 4. **Potencia estadística del ranking de lote (`23/37`):** Acertar `23/37` frente a `~26` esperados al azar no demuestra estadísticamente que `pick_ranking.py` esté invertido. `batch_first_picks` lleva `8` lotes (`4/8`) y requiere `~30` lotes prospectivos antes de cambiar el algoritmo.
> 5. **Matiz en `BTTS` con favorito `< 1,45` (`n = 174`):** El informe omitió que el `BTTS: Sí` ocurrió realmente el **`56,9 %`** (mercado `50,0 %`, motor `60,1 %`), reduciendo la sobreestimación frente a la realidad a `+3,2 pp` (aunque el Brier del mercado `0.2480` sigue siendo mejor que el del motor `0.2538`, y `0.2420` vs `0.2471` en `n = 1.478`).
> 6. **Recuento y etiquetado de `placed_bets` perdidas en `01_AUTOPSIA_PICKS_FALLIDOS.md`:** Las apuestas reales perdidas en `placed_bets` son **11** (no 10): `id=4` (`R-09`), `id=5` (`R-11`), `id=7` (`R-17`), `id=11` (`R-26`), `id=12` (`R-29`), `id=16` (`R-30`), `id=18` (`R-31`), `id=20` (`R-32`), `id=23` (`R-34`), `id=26` (`R-35`) y `id=30` (`R-39`). Todas estaban autopsiadas en `R-01..R-45`, pero la etiqueta `[APUESTA REAL]` se colocó erróneamente sobre varios picks del 23–29 dic que pertenecían a `batch_first_picks` y no a `placed_bets`.
> 7. **Estado revisado de acciones:** (a) Mantener únicamente la ampliación acotada de `NO_DATA_PUSH_FAMILIES` (sin quitar `WIN_EITHER_HALF`, incluyendo `TEAM_WIN_A_HALF`, `ON_TARGET_MOST`, `CARDS_MOST` — y en revisión `CLEAN_SHEET` y `MULTIGOAL_TEAM`); (b) medir en papel durante **30 lotes nuevos** las reglas de cuota, `context_pp` y EV conservador antes de alterar cortes; (c) posponer cualquier cambio en la fórmula de `distributions.py` a fase posterior en sombra.

---

## Índice de Volúmenes Entregables

1. **[00_INFORME_MAESTRO_Y_RESUMEN_EJECUTIVO.md](./00_INFORME_MAESTRO_Y_RESUMEN_EJECUTIVO.md)** — Diagnóstico central del cerebro analítico, balance global, respuesta a las preguntas nucleares de la auditoría y mapa ejecutivo de hallazgos.
2. **[01_AUTOPSIA_PICKS_FALLIDOS.md](./01_AUTOPSIA_PICKS_FALLIDOS.md)** — *(Máxima prioridad)* Autopsia forense individual con las 8 preguntas obligatorias y clasificación causal **A / B / C / D** de los **45 `RESPALDO` perdidos** (39 vigentes computables + 6 reemplazados/tardíos, incluyendo el 100 % de las 11 apuestas reales perdidas/nulas), los **6 picks cuantitativos `bet_authorized=1` perdidos**, y el catálogo individual completo de los **126 picks en papel perdidos** (`64 PIVOT` + `62 PICK_SECUNDARIO`). **177 derrotas auditadas sin omisiones.**
3. **[02_SESGOS_Y_ERRORES_DEL_RAZONAMIENTO.md](./02_SESGOS_Y_ERRORES_DEL_RAZONAMIENTO.md)** — Auditoría matemática, estadística y cognitiva de los sesgos del motor y de los analistas LLM, distinguiendo entre **problemas demostrados**, **hipótesis** y **oportunidades de mejora**, más evaluación de eficacia de los parches recientes (incluido el árbol de trabajo del 30-dic).
4. **[03_EVALUACION_MEJOR_PICK_POR_LOTE_Y_VICTORIAS_CON_SESGO.md](./03_EVALUACION_MEJOR_PICK_POR_LOTE_Y_VICTORIAS_CON_SESGO.md)** — Evaluación *ex-ante* de si el sistema elige el mejor pick disponible en cada lote, auditoría de **victorias afortunadas con razonamiento defectuoso** (incluidos los 3 `PICK_LLM`) y auditoría de decisiones **`NO_BET`** y descartes de preselección.
5. **[04_ANEXO_INTEGRAL_142_LOTES_Y_301_ENCUENTROS.md](./04_ANEXO_INTEGRAL_142_LOTES_Y_301_ENCUENTROS.md)** — Reconstrucción individual completa, lote por lote (`B-001` a `B-142`) y encuentro por encuentro (`301` encuentros), conservando `packet_id`, `fixture_id`, mercado, pick, candidatos descartados, razonamiento original, evidencia, diagnóstico *ex-ante* y recomendación.
6. **[05_MEJORAS_Y_PLAN_PRIORIZADO_P0_P3.md](./05_MEJORAS_Y_PLAN_PRIORIZADO_P0_P3.md)** — Propuestas de simplificación, eliminación, corrección y ajuste del cerebro analítico clasificadas en **P0, P1, P2 y P3**, con validación retrospectiva temporal *walk-forward* (`< 21-dic` vs fuera de muestra `>= 21-dic`).

---

## 1. Veredicto Central: ¿Cómo piensa realmente Bet Tactical Engine?

> **Respuesta directa a la pregunta nuclear de la auditoría:**  
> Bet Tactical Engine **posee capacidad real de comprensión futbolística, pero sufre una fractura grave entre cómo detecta el riesgo (donde razona con rigor) y cómo construye y ordena el pick jugable (donde racionaliza selecciones cortas, caras en margen o empujadas por sesgos matemáticos del motor).**

La evidencia empírica del ledger permite demostrar esta dualidad con precisión quirúrgica:

1. **El análisis futbolístico SÍ bate a la probabilidad justa sin margen (+3,76 pp), pero la ejecución pierde dinero (-0,75 u en ledger / -3,79 u en apuestas reales).**  
   En la época activa computable (`>= 2026-12-08`, `n = 130` picks principales `RESPALDO` liquidados), el sistema acierta **91 de 130 (`70,00 %`)**, superando en **+3,76 puntos porcentuales** al ancla media justa del mercado (`66,24 %`). Sin embargo, la cuota media pagada (`1,431`) exige un **`70,57 %`** de acierto para cubrir el margen comercial (*overround* / `coste_pct`) de las casas recreativas (`Bwin` y `YoSports`). El motor genera alfa futbolístico bruto, pero **regala más de 4,3 pp en margen y selección de contrato**.

2. **Paradoja de Simpson en el razonamiento contextual del LLM (Excelente detector de vetos, mal generador de empujes positivos).**  
   El reporte oficial `pivots-report` concluía `EL_CONTEXTO_MEJORA_AL_ANCLA` (`Brier 0.2488 -> 0.2449` en `AJUSTE_LLM`). Al desagregar por signo del ajuste (`context_factors`) aparece una **Paradoja de Simpson**:
   - Cuando el analista LLM **resta probabilidad o veta** (`context_pp < 0`, `n = 71`): el Brier mejora con fuerza (`0.2431 -> 0.2372`). El cerebro cualitativo detecta rotaciones, bajas estructurales, cambios de entrenador, fatiga e incentivos eliminatorios con notable precisión.
   - Cuando el analista LLM **suma probabilidad** (`context_pp > 0`, `n = 44` en `AJUSTE_LLM`; `n = 94` en `RESPALDO`): **el Brier empeora** (`0.2555 -> 0.2566` en `AJUSTE_LLM`; `0.2096 -> 0.2108` en `RESPALDO`).
   - En el carril jugable `RESPALDO`, cuando el analista se auto-concede **`context_pp > +2,0 pp`** (`n = 14`), el acierto se desploma al **`50,0 %` (`7/14`, cuando la cuota exigía `70,8 %`)**, con **`-3,86 u` (`-27,57 % ROI`)** y deterioro severo de Brier (`0.2837 -> 0.2974`) tanto en el periodo `TRAIN (< 21-dic)` (`-25,5 % ROI`) como fuera de muestra `OOS (>= 21-dic)` (`-30,3 % ROI`). **¿Por qué?** Porque cuando el analista elige un pick frágil o a cuota `1.30–1.35`, etiqueta estadísticas históricas ya públicas de `ficha_partido.md` (rachas, H2H, tabla) como `en_precio: false` para fabricar convicción.

3. **Un único defecto matemático en `distributions.py:616` explica tanto los sesgos ya parcheados como 5 fugas activas.**  
   El motor estima todas las tasas de goles, tiros, tiros a puerta, córners y tarjetas mediante una **media convexa aditiva** (`lam = 0.55 * own_shrunk + 0.45 * opp_shrunk` con encogimiento fuerte `shrink_k = 8` hacia la media de liga), en lugar de una interacción multiplicativa tipo Poisson/Dixon-Coles ($\lambda_H = \mu \cdot \alpha_H \cdot \beta_A$).  
   En partidos desiguales (`cuota favorito < 1.45`), la desigualdad algebraica entre suma y producto provoca simultáneamente:
   - Compresión del favorito e inflación del *underdog* en `1X2`/hándicaps/goles por equipo *(parcheado sintomáticamente el 6-dic y 14-dic)*.
   - **Fuga activa #1 — Inflación de `BTTS: Sí` (+10,1 pp en partidos con favorito `< 1.45`, `n = 174`):** el modelo predice `60,1 %` frente al `50,0 %` justo del mercado (`Brier shortlist 0.2896 vs 0.2536`, IC95% `[-0.0683, -0.0035]`), pero `BTTS` sigue acreditada como `LIMITADA` (`ANCHOR_MODEL`), originando fallos directos como `R-09 Málaga–Barça (0-6)` y `R-15 Hearts–Motherwell (3-0)` y falsos `PICK_LLM` como `Arsenal–Bournemouth` y `Porto–Estrela`.
   - **Fuga activa #2 — Inflación de `Under` de goles y tiros en partidos con favorito muy fuerte (`fav < 1.45`, `n = 186`):** en `Menos de 3,5 goles`, la realidad acierta `46,2 %` (mercado `55,5 %`) y el motor predice **`62,3 %` (+16,1 pp de sobreestimación)**, alimentando `+DATOS` en `GOALS_FT` donde el empuje del modelo empeora el Brier tanto en `TRAIN` (`0.1582 -> 0.1591`) como en `OOS` (`0.1452 -> 0.1463`, ROI `-24,7 %` cuando `p_model >= p_mkt + 5 pp`).
   - **Fuga activa #3 — Mezcla de líneas de EQUIPO y de PARTIDO en `ON_TARGET_COLLECTIVE` y `SHOTS_COLLECTIVE` bajo `ANCHOR_MODEL`:** las líneas por equipo (`FC Barcelona Menos de 8,5 tiros a puerta`, `Cruz Azul Más de 4,5 SOT`) comparten etiqueta de familia con los totales del partido y reciben ancla `MODELO` con Brier catastrófico (`0.2591 vs 0.2230` del mercado en `TEAM:UNDER`).
   - **Fuga activa #4 — Familias de fuerza relativa o split de equipo no incluidas en las listas de bloqueo de `+DATOS`:** `TEAM_WIN_A_HALF` (bug de nombre: `engine_numbers.py` bloquea `"WIN_EITHER_HALF"`, pero el catálogo emite `"TEAM_WIN_A_HALF"`), `CLEAN_SHEET` (equivalente exacto a `Rival Menos de 0,5 goles`, causante de `R-24`), `MULTIGOAL_TEAM` (causante de `R-27/R-28 Lecce–Inter 1-5`), `ON_TARGET_MOST` (`ROI -42,5 %`), `CARDS_MOST` (`ROI -40,2 %`), `CARDS_FT_HOME`, `SAVES_TEAM` y `GOALS_WINDOW_TEAM`.

4. **El ranking de «Mejor Pick del Lote» (`pick_ranking.py`) está invertido dentro del carril jugable.**  
   En los **37 lotes con 2 o más picks `RESPALDO` liquidados**:
   - El **#1 del lote según `pick_ranking.py`** acierta **`23/37` (`62,2 %` frente a `72,5 %` exigido)** y pierde **`-5,51 u` (`-14,89 % ROI`)** — cayendo en el tramo fuera de muestra (`>= 21-dic`) a **`5/11` (`45,5 %`, `-38,45 % ROI`)** y en `batch_first_picks` bloqueados en vivo a **`4/8` (`50,0 %`, `-2,27 u`)**.
   - Los **picks #2 a #4 de esos mismos 37 lotes** aciertan **`55/74` (`74,3 %` frente a `69,4 %` exigido)** y ganan **`+5,59 u` (`+7,55 % ROI`)**.  
   `pick_ranking.py` premia la probabilidad nominal bruta inflada (`p_anchor + context_pp`) sin descontar el coste de margen (`1/cuota - p_anchor`), catapultando al #1 del lote precisamente a las **trampas de cuota `1.30–1.35` (`-14,47 % ROI`)** y a las **narrativas infladas con `context_pp > +2 pp` (`-27,57 % ROI`)**.

---

## 2. Cuadro de Mando Global Auditado

| Carril / Subconjunto | Muestra Liquidada | Aciertos (%) | % Exigido por Cuota | Ancla Justa Media | PnL Plano (u) | ROI Plano | Diagnóstico Analítico |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **`RESPALDO` (Época activa `>= 08-dic`, computable)** | **130** *(+1V, +1W)* | **91 (70,0 %)** | 70,57 % | 66,24 % | **-0,75 u** | **-0,58 %** | Bate al mercado justo (+3,76 pp), pero el vig anula el margen. |
| — Subconjunto `Cuota <= 1.35` | 40 | 26 (65,0 %) | 75,80 % | 70,60 % | **-5,79 u** | **-14,47 %** | **Fuga P0:** derivados de alto margen y techos/mitades frágiles. |
| — Subconjunto `Cuota > 1.35` | 90 | 65 (72,2 %) | 68,20 % | 64,30 % | **+5,04 u** | **+5,60 %** | Rentable en `TRAIN` (+7,25 %) y positivo en `OOS` (+0,78 %). |
| — Subconjunto `context_pp > +2,0 pp` | 14 | 7 (50,0 %) | 70,80 % | 66,20 % | **-3,86 u** | **-27,57 %** | **Fuga P0:** sobreconfianza y doble conteo de datos públicos. |
| — **Zona calibrada (`Cuota > 1.35` y `context_pp <= +2 pp`)** | **80** | **59 (73,8 %)** | **68,20 %** | **64,30 %** | **+6,19 u** | **+7,74 %** | Rentable en `TRAIN` (`+8,37 %`) y en `OOS` (`+5,56 %`). |
| — Casa `Bwin` (`RESPALDO`) | 84 | 61 (72,6 %) | 71,00 % | 66,70 % | **+2,36 u** | **+2,81 %** | Catálogo más amplio y mejor ejecución relativa. |
| — Casa `YoSports` (`RESPALDO`) | 46 | 30 (65,2 %) | 69,70 % | 65,40 % | **-3,11 u** | **-6,76 %** | Penalizada por líneas derivadas Kambi y cierres tempranos. |
| — Analista `claude_code` (`RESPALDO`) | 54 | 43 (79,6 %) | 70,90 % | 66,50 % | **+7,14 u** | **+13,22 %** | Menor inflación de `context_pp` y mejor lectura estructural. |
| — Analista `gemini_carbon` (`RESPALDO`) | 30 | 19 (63,3 %) | 71,80 % | 67,50 % | **-3,49 u** | **-11,63 %** | Abuso de cuotas `1.32–1.38`, derivados por mitades y `+pp`. |
| **Apuestas Reales (`placed_bets`)** | **30** *(29 W/L + 1V)* | **18 (62,1 %)** | ~70,4 % | ~66,1 % | **-3,79 u** | **-12,63 %** | Penalizadas por selección del #1 de lote defectuoso; CLV med `0,0 %`. |
| **`PICK_LLM` (Congelado el 29-dic)** | 3 | 3 (100,0 %) | 50,6 % | 46,9 % | +3,73 u | +124,3 % | `n=3` no significativo; 2/3 usaban ancla `MODELO` sesgada en `BTTS`. |
| **`PIVOT` (Papel, `>= 08-dic`)** | 127 | 71 (55,9 %) | ~49,5 % | ~46,0 % | **-6,76 u** | **-5,32 %** | Fuga concentrada en `CORNERS_TEAM` (`1/9`, `-7,23 u`) y `1X2` (`2/11`, `-5,98 u`). |
| **`PICK_SECUNDARIO` (Papel, `>= 08-dic`)** | 97 | 39 (40,2 %) | ~34,5 % | ~31,5 % | **+0,95 u** | **+0,98 %** | `PLAYER_SCORER` muy positivo (`24/57`, `+7,19 u`); props antiguas `-14,15 u`. |
| **Cuantitativos iniciales (`bet_authorized=1`, pre-época)** | 9 | 3 (33,3 %) | 49,3 % | 44,1 % | **-3,28 u** | **-36,44 %** | Confirmó que el motor puro de conteos/props no tiene ventaja autónoma. |

---

## 3. Síntesis de la Autopsia de los Picks Fallidos (Sección 3)

En **[01_AUTOPSIA_PICKS_FALLIDOS.md](./01_AUTOPSIA_PICKS_FALLIDOS.md)** se auditan individualmente las **45 filas perdidas de `RESPALDO`** (en 41 partidos, incluyendo las **10 derrotas reales en `placed_bets`**), los **6 cuantitativos autorizados perdidos** y los **126 picks perdidos en papel**.

### Distribución Causal Primaria de los 45 `RESPALDO` Fallidos

| Categoría Causal Primaria | Casos (`n = 45`) | % del Total | Casos Reales (`placed_bets`, `n = 10`) | Diagnóstico Operativo |
| :--- | :---: | :---: | :---: | :--- |
| **A. Error de razonamiento del motor o del analista** | **26** | **57,8 %** | **6 / 10** (`R-30, R-31, R-36, R-38, R-39, R-40`) | Sesgo aditivo del motor (`BTTS`, `Under` ante favorito, hándicap `+1.5/+3.5`, techos de goles), falacia del veto asimétrico, contratos derivados `1.30–1.35` con margen >8 % e inflación de `context_pp`. |
| **B. Incertidumbre inherente al fútbol (selección razonable)** | **11** | **24,4 %** | **2 / 10** (`R-43, R-44`) | Picks con tesis táctica coherente, precio cercano a referencia justa y sin contradicciones graves donde ocurrió el escenario adverso contemplado (`25–35 %` de probabilidad). **No deben generar reglas nuevas.** |
| **C. Acontecimiento extraordinario o guion extremo** | **4** | **8,9 %** | **0 / 10** | Autogoles tempranos o finales (`R-08` autogol `18'`, `R-22` autogol `87'` en `Juventus–Monza 1-2`), o descuentos extremos (`R-04` gol `90+4'` tras `0-0` HT) sobre lecturas base aceptables. |
| **D. Problema de información previa (XI / bajas / cierre `sin-xi`)** | **4** | **8,9 %** | **2 / 10** (`R-42, R-45`) | Dependencia oculta de alineación en cierres `sin-xi`: ausencia no detectada del 9 titular `Kion Etete` en `R-45 Newport–Shrewsbury (0-0)`, rotaciones coperas post-virus en `R-38`, XI ultra-conservador en `R-42` o regla rígida `RESPALDO_CONTRA_MOTOR` previa al parche en `R-20/R-21`. |

*(Nota metodológica: varios casos presentan causa mixta — por ejemplo, `R-30 Schalke–Gladbach` y `R-36 Kifisia–Kalamata` perdieron con goles en `90+4'` y `90+7'`, pero su causa primaria es **A** porque la elección previa del contrato derivado a `1.35` violaba principios básicos de valor esperado o contradecía el propio veto del cierre; `R-38 Keçiörengücü–Kocaelispor` combina **A** + **D**).*

---

## 4. Los 8 Patrones de Error Recurrente que Explican la Fuga de Valor

1. **Falacia del Veto Asimétrico («Veto al Primo Mayor, Apuesta al Primo Menor»):**  
   El analista desmonta con brillantez una tesis en el cierre, pero en vez de pivotar al lado opuesto o buscar un eje ortogonal, elige una versión «suavizada» de la misma tesis rota a cuota `1.31–1.53`:
   - `R-02 Betis–Como`: veta `Más de 3,5` porque el Como viene de `2,0` goles/p y `0/5 BTTS` sin Kean ni Milla → juega `Más de 2,5 @1.49` (`0-0`).
   - `R-25 Kasımpaşa–Fenerbahçe`: veta `BTTS Sí` porque la sanción de Demirbay hunde la progresión local → juega `Kasımpaşa marca: Sí @1.47` (`0-0`).
   - `R-35 Başakşehir–Bursaspor`: veta `BTTS Sí` porque los goles de Bursaspor son en 2.ª/3.ª división y falta su estrella Iheanacho (22/41 goles) → juega `Başakşehir gana sin recibir: No @1.31`, que exige gol visitante en el ~85 % de escenarios (`2-0`).
   - `R-36 Kifisia–Kalamata`: veta `Más de 3,5` por giro defensivo al `4-1-4-1`, fatiga y penaltis directos → juega `Multigol 2-5 @1.35` (`0-1` en el `90+7'`).
   - `R-38 Keçiörengücü–Kocaelispor`: advierte riesgo de rotación local post-virus en copa → juega `Kocaelispor Menos de 2,5 @1.34` con `+3,0 pp` (`2-4`, `0-3` al `30'`).
   - `R-41 Hapoel Petah Tikva–Maccabi Haifa`: veta `Menos de 2,5 FT` al descubrir que el local descansó 4 días (no 11) y perdió a su portero titular Omer Katz tras encajar 5 en Copa → juega `1.ª parte Menos de 1,5 @1.53` (`1-2` HT, `2-5` FT).

2. **Refugio en Derivados Kambi/Bwin de Alto Margen (`1.30–1.35`, vig `8 %–14 %`):**  
   Contratos como `<Equipo> marca en ambas partes: No`, `<Equipo> gana sin recibir: No`, `<Equipo> va por delante en cualquier momento: Sí` o `Multigol 1-3 / 2-5` cobran entre **8 % y 13 % de margen** (calculado vía `PRECIO_SIN_MARGEN_MAX_2VIAS` porque ni siquiera pertenecen a familias estándar auditadas por Pinnacle) y ocultan fragilidad binaria ante cualquier gol aislado o descuento.

3. **Ilusión de «Techo Seguro» en Favoritos Dominantes (`Under` de equipo/partido o Hándicap `+1.5 / +2 / +3.5`):**  
   Impulsados por la compresión aditiva del motor (`p_model = 0.80–0.94`), los analistas apuestan contra goleadas de equipos muy superiores (`Arsenal -1.5 -> Bournemouth +1.5`, `Real Madrid -3.5 -> Osasuna +3.5`, `Inter Multigol 1-3`, `Benfica Menos de 4,5`, `Marítimo +2 vs Braga`, `Getafe–Escaldes Menos de 3,5`, `Bayern–Slavia Menos de 4,5`), ignorando que cuando el favorito marca pronto el bloque bajo se rompe y la distribución de goles tiene cola derecha pesada.

4. **Confusión entre «Probabilidad Alta» y «Buena Selección»:**  
   Un pick con `70 %` de probabilidad real a cuota `1.32` (`75,8 %` implícito) tiene **`EV = -7,6 %`**: es una **mala apuesta aunque gane el 70 % de las veces**. El motor y el prompt de `RESPALDO` tras congelar `valor` el 29-dic incentivan maximizar acierto nominal sin exigir un suelo de eficiencia de precio (`EV_conservador >= -1,5 %` o tope de `coste_pct`).

5. **Doble Conteo de Información Pública (`en_precio: false`):**  
   Tablas clasificatorias, balances H2H de varios años, promedios de temporada de `ficha_partido.md` y bajas conocidas días antes se marcan reiteradamente como «fuera de precio».

6. **Ceguera a la Regresión xG y a la Brecha de Categoría en Rachas Crudas:**  
   Se toman frecuencias `k/n` pequeñas (`Braga 1/10 victorias por 2+ fuera`, `PSV 13/13 victorias HT`, `Bursaspor 19/20 marcando`) al pie de la letra incluso cuando el propio dossier muestra divergencia masiva de xG (`Braga 9,66 xG para 4 goles` en `R-40`) o cambio de división (`R-35`, `R-38`).

7. **Agujero de Props de Jugador en el Pick Principal (`RESPALDO`):**  
   Aunque el 11-dic se prohibieron props no goleadoras en `PICK_SECUNDARIO` (`SECUNDARIO_PROP_NO_GOLEADOR`), `backup_pick.py` **no bloquea `PLAYER_*` como pick principal**, permitiendo el 29-dic que `Jack Moylan 1+ tiro a puerta @1.41` (`coste_pct = 9,3 %`, `+2,5 pp` de contexto) saliera como `RESPALDO` jugable en `Birmingham–Cardiff` (victoria afortunada `3-4` que destapa una vulnerabilidad crítica).

8. **Evaluación Sesgada de los Propios Reportes de Control (`pivots-report` y `picks-ranking-report`):**  
   - `pivots-report` agrega ajustes positivos y negativos (ocultando que los `+pp` destruyen Brier).
   - `picks-ranking-report` mezcla `RESPALDO` (`@1.42`) con `PICK_SECUNDARIO` (`@3.18`) y usa el semáforo `FAMILIA_EN_VERDE` calculado **en la misma muestra** (*lookahead in-sample*), creando la ilusión de que `pick_ranking.py` ordena bien cuando dentro de `RESPALDO` hace exactamente lo contrario.

---

## 5. Evaluación de las Correcciones Recientes (incluido el 30 de diciembre)

| Parche / Cambio Reciente | Estado Verificado | Efectividad y Puntos Ciegos Restantes |
| :--- | :---: | :--- |
| **Silencio del motor en `1X2` / Hándicaps (`RESULT_FAMILIES`, 6-dic) y `GOALS_TEAM`/`CORNERS_TEAM` (`TEAM_SPLIT_FAMILIES`, 14-dic)** | Activo | **Parcialmente efectivo:** frenó errores tipo `Lokomotiva +3` por `RESPALDO_CONTRA_MOTOR`, pero dejó abiertas `BTTS`, `GOALS_FT` (Under en partidos desiguales), `ON_TARGET_COLLECTIVE` (líneas de equipo), `CLEAN_SHEET`, `MULTIGOAL_TEAM` y el bug de nombre `WIN_EITHER_HALF` vs `TEAM_WIN_A_HALF`. |
| **Prohibición de props no goleadoras en `PICK_SECUNDARIO` (11-dic)** | Activo | **Muy efectivo en papel:** cortó una sangría de `-14,15 u` y llevó `PICK_SECUNDARIO` a terreno positivo (`+0,95 u`, con `PLAYER_SCORER` en `+7,19 u`). **Punto ciego:** falta extender el bloqueo de props al carril principal `RESPALDO`. |
| **Congelación del carril `PICK_LLM` (`valor = CONGELADO`, 29-dic)** | Activo | **Prudente a corto plazo**, pero desplazó la presión psicológica del analista hacia `RESPALDO`, provocando en los días 28–29 dic varios picks `1.33–1.38` de alto margen (`R-39, R-40, R-43, R-44`) y props de jugador (`Moylan @1.41`). |
| **Parches del 30-dic (en *working tree*): quitar `+DATOS` de `GOALS_H1`, preservar números colectivos en refresh, alinear preselección con pick principal, extraer árbitro del research y alertas XI de jugadores clave** | En *working tree* (sin lotes posteriores aún) | **Bien orientados:** quitar `+DATOS` de `GOALS_H1` corrige una fuga real (`R-39`, `R-41`), y la alerta XI de jugador clave ataca directamente fallos como `R-45 (Kion Etete)`. **Insuficiente por sí solo** si `+DATOS` sigue activo en `GOALS_FT`, `CLEAN_SHEET`, `MULTIGOAL_TEAM`, `TEAM_WIN_A_HALF` y si `BTTS`/`ON_TARGET_COLLECTIVE` siguen como `ANCHOR_MODEL`. |

---

## 6. Hoja de Ruta Ejecutiva: Simplificar Antes que Acumular Reglas

Siguiendo el principio rector de esta auditoría (**«prefiero descubrir que una parte del enfoque actual está equivocada y eliminarla antes que seguir acumulando complejidad sobre una base incorrecta»**), el plan detallado en **[05_MEJORAS_Y_PLAN_PRIORIZADO_P0_P3.md](./05_MEJORAS_Y_PLAN_PRIORIZADO_P0_P3.md)** no añade parches casuísticos por cada derrota, sino que **simplifica y sanea la arquitectura mental del motor**:

- **P0.1 (Eliminar empujes matemáticos sin valor fuera de muestra):** Retirar `+DATOS` y `ANCHOR_MODEL` de todas las familias salvo `CORNERS_TOTAL` (única familia colectiva donde el modelo mejora o iguala al mercado sin sesgo de fuerza relativa) hasta sustituir el estimador aditivo de `distributions.py:616`; separar `TEAM` vs `TOTAL` en tiros/SOT y corregir `TEAM_WIN_A_HALF`.
- **P0.2 (Asimetría estricta del contexto LLM):** Conservar los `context_factors` negativos como herramienta de veto/degradación (donde está demostrado que mejoran el Brier), pero **no sumar `context_pp > 0` ni en el umbral de selección ni en `pick_ranking.py`** (o caparlo estrictamente a `0 pp` en ranking y `+1,0 pp` sólo con evento verificable de XI confirmado).
- **P0.3 (Reemplazar `pick_ranking.py` por Valor Conservador Neto de Margen y bloquear props/trampas `<= 1.35` sin respaldo Pinnacle):** Ordenar los picks jugables por `EV_conservador` neto de `coste_pct` (con piso general recomendado `1.36`, o `1.30–1.35` únicamente si `coste_pct <= 5,5 %` y Pinnacle confirma `EV >= -1,0 %`) y cerrar el agujero de `PLAYER_*` en `RESPALDO`. En validación *walk-forward*, este cambio pasa el #1 de lote de **`-14,89 % ROI` (`-38,45 %` OOS)** a **`+20,92 % ROI` (`+2,82 %` OOS)**.
- **P1 (Coherencia de veto/pivote, regresión xG explícita y bloqueo `sin-xi` por dependencia de jugador/rotación copera):** Impedir que tras vetar una hipótesis por un factor estructural se elija un contrato derivado que dependa del mismo factor; exigir contraste goles vs xG antes de validar techos de *underdog*; y postergar a `xi-confirmado` (o `NO_BET`) partidos de copa/rotación cuando la tesis dependa de un jugador concreto.
- **P2 (Reemplazo del estimador aditivo en `distributions.py:616` por interacción multiplicativa Poisson/Dixon-Coles con anclaje a totales de mercado y estandarización de analista/research):** Corregir la raíz matemática en vez de mantener listas negras de familias, y auditar la brecha de disciplina entre prompts/ejecuciones de `gemini_carbon` (`-11,6 % ROI`) y `claude_code` (`+13,2 % ROI`).
- **P3 (Experimentos controlados fuera de muestra):** Reapertura selectiva de un carril de valor (`1.60–2.40`) sólo cuando exista divergencia real frente a Pinnacle o tras confirmación de XI oficial, y explotación estructurada del único nicho secundario con alfa demostrado (`PLAYER_SCORER`, `+7,19 u`, CLV positivo).
