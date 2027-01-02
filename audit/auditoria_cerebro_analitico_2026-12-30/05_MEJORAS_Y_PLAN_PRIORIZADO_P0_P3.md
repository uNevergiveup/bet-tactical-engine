# 05. MEJORAS EN EL CEREBRO ANALÍTICO Y PLAN DE CORRECCIONES PRIORIZADO (P0–P3)

**Objetivo (Secciones 5 y 6 de la Auditoría):** Plantear mejoras concretas —evaluando qué conviene **Eliminar, Simplificar, Corregir, Ajustar y Añadir**— sin volver el sistema más complejo ni hiper-conservador, evitando convertir derrotas aisladas en reglas (*anti-overfitting*), y clasificando cada propuesta en **P0, P1, P2 y P3** con evidencia empírica, módulo afectado, efectos secundarios y protocolo de verificación retrospectiva *walk-forward* / fuera de muestra.

> [!IMPORTANT]
> ### FE DE ERRATAS Y REVISIÓN DEL PLAN DE ACCIÓN (2026-12-31)
> **El bloque P0 original NO debe aprobarse ni ejecutarse como paquete.** Tras la revisión estadística y de código del 31-dic, la hoja de ruta queda corregida así:
> 1. **Aplicar solo el parche pequeño de `NO_DATA_PUSH_FAMILIES`** *(ya aplicado en local sin commit)*: añadir `TEAM_WIN_A_HALF` (sin eliminar `WIN_EITHER_HALF`, que es un mercado distinto con `1.087` obs), `ON_TARGET_MOST` y `CARDS_MOST` — y evaluar igualmente `CLEAN_SHEET` / `MULTIGOAL_TEAM`. `WIN_TO_NIL` y `LEADS_AT_ANY_TIME` ya estaban protegidos en `RESULT_FAMILIES`, y `PLAYER_SHOTS`/`PLAYER_FOULS_COMMITTED`/`PLAYER_TACKLES` ya estaban bloqueados en `PAPER_ONLY_PROPS` (con `PLAYER_ON_TARGET` permitido por decisión explícita del usuario).
> 2. **P0.2, P0.3 y la tabla de la Sección 3 pasan a medición prospectiva en papel (30 lotes nuevos):** La partición `< 21-dic` / `>= 21-dic` no era un verdadero *out-of-sample* (los cortes `<= 1,35` y `context_pp > +2 pp` se eligieron tras ver los 130 picks; una permutación nula replica `+7,74 %` el `32 %` de las veces; y sin el castigo ad-hoc a `<= 1,35`, EV conservador hace `-2,68 u` en los 11 lotes `>= 21-dic`). Por tanto, **no se cambian todavía ni el piso de cuota ni `pick_ranking.py`**: se registran en sombra durante 30 lotes nuevos.
> 3. **P1.1 («Veto asimétrico») rebajado a observación:** Al incluir victorias, el patrón acierta `20/29` (`69 %`), en línea con el `70 %` global.
> 4. **P2.1 (`distributions.py`):** Pospuesto a fase posterior en sombra; tener presente que `goals` ya aplica `recalibrate_goal_rate` (`level`/`stretch`) tras la línea 616.

---

## 1. Filosofía de Intervención: Simplificar Antes que Acumular Parches

La historia reciente del motor muestra un patrón clásico de **acumulación defensiva de parches sobre una raíz defectuosa**:
1. `distributions.py:616` introdujo una tasa aditiva (`0.55 * own + 0.45 * opp`) con encogimiento fuerte (`shrink_k = 8`).
2. Como comprimía a los favoritos en `1X2`, el 6-dic se creó una lista de exclusión (`RESULT_FAMILIES`).
3. Como seguía comprimiendo goles y córners por equipo, el 14-dic se creó otra lista (`TEAM_SPLIT_FAMILIES`).
4. Como seguía deformando la 1.ª parte, el 30-dic se sacó `GOALS_H1` de `+DATOS`.
5. Mientras tanto, el mismo sesgo siguió vivo en `BTTS`, `GOALS_FT`, `ON_TARGET_COLLECTIVE`, `CLEAN_SHEET`, `MULTIGOAL_TEAM`, `WIN_TO_NIL`, `LEAD_ANYTIME` y `TEAM_WIN_A_HALF`.

**Nuestra primera recomendación estructural no es añadir una quinta lista negra de 14 excepciones, sino invertir la carga de la prueba:**

### Mapa de Qué Eliminar, Simplificar, Corregir, Ajustar y Añadir

| Acción | Qué Hacemos en el Cerebro Analítico | Por Qué Mejora sin Sobreajustar |
| :--- | :--- | :--- |
| **ELIMINAR** | 1. Eliminar `+DATOS` (`0.70 mkt + 0.30 mod`) y `ANCHOR_MODEL` de **todas** las familias salvo `CORNERS_TOTAL` mientras el motor sea aditivo.<br>2. Eliminar la suma de `context_pp > 0` del cálculo de `pick_ranking.py` y de la elegibilidad de `RESPALDO`.<br>3. Eliminar la obligación implícita de rellenar `pivots` en papel y de forzar un `RESPALDO` cuando ningún mercado supera el suelo de precio. | Quita tres fuentes demostradas de ruido negativo (`GOALS_FT OOS -24,7 % ROI`, `BTTS shortlist Brier 0.2896`, `context_pp > +2 pp -27,6 % ROI`) y reduce código y reglas. |
| **SIMPLIFICAR** | Sustituir los 21 ajustes heurísticos ad-hoc de `pick_ranking.py` (con semáforo `FAMILIA_EN_VERDE` *in-sample*) por una fórmula transparente de **Valor Esperado Conservador Neto de Margen (`EV_conservador`)**. | Pasa de 21 constantes arbitrarias a una métrica económica directa que sube el #1 de lote de `-14,9 % ROI` a `+20,9 % ROI` (`+2,8 %` OOS). |
| **CORREGIR** | 1. Prohibir `PLAYER_*` como pick principal `RESPALDO` (`backup_pick.py`).<br>2. Corregir el bug de nombre `"WIN_EITHER_HALF"` → `"TEAM_WIN_A_HALF"` y añadir `CLEAN_SHEET`, `WIN_TO_NIL`, `MULTIGOAL_TEAM`, `LEAD_ANYTIME`, `ON_TARGET_MOST`, `CARDS_MOST` y líneas de equipo de `ON_TARGET_COLLECTIVE`/`SHOTS_COLLECTIVE` al bloqueo de `motor_signal`.<br>3. Separar evaluación de `pivots-report` por signo (`+pp` vs `-pp`) y `picks-ranking-report` *dentro* de `RESPALDO` en *walk-forward*. | Cierra bugs objetivos verificados en producción (`Jack Moylan @1.41`, `R-24`, `R-28`, `R-35`, `R-45`) y corrige la ceguera de los reportes de control. |
| **AJUSTAR** | 1. Piso de eficiencia/cuota en `RESPALDO`: exigir `cuota >= 1.36` (permitiendo `1.30–1.35` **sólo** si `coste_pct <= 5,5 %` y Pinnacle confirma `EV >= -1,0 %`) y tope de `coste_pct <= 8,5 %` / `EV_conservador >= -4,5 %`.<br>2. Tratar capturas post-XI (`price_captured_before_confirmed_xi = false`) como `en_precio: true` para alineaciones. | Elimina la sangría de `-5,79 u` (`-14,47 % ROI`) en derivados `1.30–1.35` sin perder favoritos limpios validados por Pinnacle (`Bayern @1.32` con Pinnacle `72,9 %`). |
| **AÑADIR** | 1. Regla de **Coherencia Veto → Selección** (impedir elegir primos derivados que mueren por la misma causa del veto).<br>2. Indicador explícito de **Regresión xG (`Goles - xG`) y Brecha de Categoría/Sede Compartida** en `ficha_partido.md`.<br>3. Puerta `REQUIRES_CONFIRMED_XI` para `RESPALDO` en Copas o rotaciones `< 80 h` cuando el mecanismo dependa de un jugador concreto (`> 35 %` de cuota de gol) o brote médico.<br>4. *(En P2)* Reemplazo del estimador aditivo en `distributions.py:616` por interacción multiplicativa Poisson/Dixon-Coles. | Ataca patrones repetidos (9 derrotas por veto asimétrico, `R-38`, `R-40`, `R-45`) atacando la causa cognitiva general, no un partido suelto. |

---

## 2. Plan de Correcciones Priorizado (P0, P1, P2, P3)

---

### PRIORIDAD P0 — Errores de Razonamiento y Selección que Provocan Apuestas Incorrectas Hoy

#### **P0.1 — Desactivar `+DATOS` y `ANCHOR_MODEL` fuera de `CORNERS_TOTAL` y cerrar las fugas de familias de equipo/resultado en `motor_signal`**
- **Evidencia que la justifica:**
  - En **145.077 observaciones emparejadas**, `GOALS_FT +DATOS` empeora el Brier del mercado tanto en `TRAIN < 21-dic` (`0.1582 -> 0.1591`) como en `OOS >= 21-dic` (`0.1452 -> 0.1463`), y cuando el modelo empuja `>= +5 pp` produce **`-11,3 % ROI` (`TRAIN`) y `-24,7 % ROI` (`OOS`)**.
  - `BTTS` como `ANCHOR_MODEL` infla `+10,1 pp` el `Sí` en partidos con favorito `< 1.45` (`n = 174`) y tiene Brier en `shortlist` significativamente peor que el mercado (`0.2896 vs 0.2536`, IC 95 % `[-0.0683, -0.0035]`), causando `R-09, R-10, R-15` y 2 falsos `PICK_LLM`.
  - `ON_TARGET_COLLECTIVE` mezcla líneas por equipo (`TEAM:UNDER` Brier `0.2591 vs 0.2230`) con totales (`TOTAL:UNDER` `ROI -27,1 %`).
  - `TEAM_WIN_A_HALF` (bug de nombre `"WIN_EITHER_HALF"`), `CLEAN_SHEET` (`R-24`, OOS `ROI -23,3 %`), `MULTIGOAL_TEAM` (`R-27/R-28`), `WIN_TO_NIL` (`R-35`), `LEAD_ANYTIME` (`R-45`), `ON_TARGET_MOST` (`-42,5 %`) y `CARDS_MOST` (`-45,3 %`) siguen filtrando sesgo aditivo.
- **Problema que resuelve:** Impide que el motor estadístico empuje al analista hacia *unders* falsos en partidos desiguales, `BTTS Sí` falsos contra colistas y mercados por equipo disfrazados.
- **Cambio concreto:**
  1. En `bet_engine/context/engine_numbers.py`: restringir `ANCHOR_MODEL` / mezcla `+DATOS` exclusivamente a `CORNERS_TOTAL` (y dejar todas las demás familias colectivas ancladas a `MERCADO_SIN_MARGEN` — o `Pinnacle` cuando exista equivalencia directa 2-vías/1X2).
  2. Corregir `"WIN_EITHER_HALF"` → `"TEAM_WIN_A_HALF"` e incluir `CLEAN_SHEET`, `WIN_TO_NIL`, `MULTIGOAL_TEAM`, `LEAD_ANYTIME`, `ON_TARGET_MOST`, `CARDS_MOST`, `SAVES_TEAM`, `GOALS_WINDOW_TEAM` y cualquier `selection_id` con prefijo `home_`/`away_` dentro de `ON_TARGET_COLLECTIVE` y `SHOTS_COLLECTIVE` en el conjunto de familias donde `backup_pick.motor_signal` devuelve `SIN_SENAL` (sin penalizar favoritos ni avalar techos de *underdog*).
- **Componente afectado:** `bet_engine/context/engine_numbers.py` y `bet_engine/context/backup_pick.py`.
- **Posibles efectos secundarios:** El motor dejará de «opinar numéricamente» sobre goles totales y `BTTS` hasta que se corrija `distributions.py` en P2. **Efecto neto positivo demostrado:** el ancla pura de mercado tiene mejor Brier en el 100 % de esas familias tanto en `TRAIN` como en `OOS`.
- **Cómo comprobar que mejora el motor:** Re-ejecutar el test *walk-forward* sobre `observations` y `shortlist_candidates`: el Brier del ancla debe igualar a `BR_MKT` (`0.1452` en `GOALS_FT OOS` y `0.2536` en `BTTS shortlist`) y desaparecer el 100 % de los falsos avisos `RESPALDO_CONTRA_MOTOR` en mercados derivados de resultado.

---

#### **P0.2 — Asimetría estricta en `context_factors`: conservar los vetos/degradaciones (`< 0 pp`) y anular los auto-empujes (`> 0 pp`) en selección y ranking**
- **Evidencia que la justifica:**
  - `context_pp < 0` (`n = 71` en `AJUSTE_LLM`) reduce el Brier de `0.2431` a `0.2372`.
  - `context_pp > 0` empeora el Brier tanto en `AJUSTE_LLM` (`0.2555 -> 0.2566`) como en `RESPALDO` (`0.2096 -> 0.2108`).
  - `context_pp > +2,0 pp` en `RESPALDO` (`n = 14`) colapsa al **`50,0 %` de acierto (`-3,86 u`, `-27,57 % ROI`)**, repitiéndose en `TRAIN < 21-dic` (`4/8 = 50,0 %`, `-25,50 % ROI`) y en `OOS >= 21-dic` (`3/6 = 50,0 %`, `-30,33 % ROI`).
- **Problema que resuelve:** Corta de raíz la racionalización *post-hoc* donde el analista etiqueta estadísticas históricas de `ficha_partido.md` (H2H, rachas `13/13`, clasificación, promedios de córners ya leídos por el modelo) como `en_precio: false` para inflar artificialmente `p_llm`.
- **Cambio concreto:**
  1. Definir la probabilidad efectiva conservadora de todo pick como **`p_conservadora = p_anchor + min(0, context_pp)`** tanto en `pick_ranking.py` como en las puertas de elegibilidad de `backup_pick.py`.
  2. Mantener el campo `context_factors` en el JSON de cierre (`cierre_decision_schema.py`) para trazabilidad y auditoría futura, pero prohibir en `tactical_method.py` / `research_check.py` declarar `en_precio: false` sobre cualquier métrica procedente de `ficha_partido.md` (H2H, rachas pasadas, tabla) o sobre alineaciones cuando `price_captured_before_confirmed_xi == false`.
  3. Desglosar `tools/ledger_cli.py pivots-report` en dos filas obligatorias: `AJUSTES_NEGATIVOS (context_pp < 0)` y `AJUSTES_POSITIVOS (context_pp > 0)`.
- **Componente afectado:** `bet_engine/ledger/pick_ranking.py`, `bet_engine/context/backup_pick.py`, `bet_engine/context/research_check.py` y `bet_engine/ledger/llm_pivots.py` (reporte).
- **Posibles efectos secundarios:** Ningún pick mediocre en precio podrá escalar al #1 del lote gracias a una narrativa entusiasta del LLM; a cambio, si en el futuro existe un catalizador positivo genuino post-XI antes de que se mueva la cuota, la propia cuota pre-movimiento ya tendrá un `p_anchor`/Pinnacle competitivo sin necesitar `+4 pp` inventados.
- **Cómo comprobar que mejora el motor:** En validación retrospectiva temporal (`< 21-dic` y `>= 21-dic`), el Brier de `p_conservadora` mejora inmediatamente de `0.2108` a `0.2096` global (y de `0.2974` a `0.2837` en los casos inflados) y desaparecen del #1 del lote fallos como `R-31 (PSV HT +4pp)`, `R-38 (Kocaelispor +3pp)` y `R-44 (Port Vale +2.5pp)`.

---

#### **P0.3 — Reforma de `pick_ranking.py` y `backup_pick.py`: Ranking por `EV_conservador` Neto de Margen, Filtro `1.30–1.35` y Cierre del Agujero `PLAYER_*` en `RESPALDO`**
- **Evidencia que la justifica:**
  - `Cuota <= 1.35` en `RESPALDO` (`n = 40`): **`26/40` (`65,0 %` vs `75,8 %` req), `-5,79 u` (`-14,47 % ROI`)** (`TRAIN`: `-5,40 %`; `OOS`: **`-29,60 %`**), frente a `Cuota > 1.35` (`n = 90`): **`65/90` (`72,2 %` vs `68,2 %` req), `+5,04 u` (`+5,60 % ROI`)**.
  - Combinando `Cuota > 1.35` y `context_pp <= +2,0 pp` (`n = 80`): **`59/80` (`73,8 %`), `+6,19 u` (`+7,74 % ROI`)**, rentable tanto en `TRAIN` (`+8,37 % ROI`) como en `OOS` (`+5,56 % ROI`, frente al `-11,21 %` del baseline OOS!).
  - En los **37 lotes multi-pick**, el #1 actual de `pick_ranking.py` pierde **`-5,51 u` (`-14,89 % ROI`; `-38,45 %` OOS)** mientras que el ranking propuesto por `EV_conservador` neto de margen gana **`+7,74 u` (`+20,92 % ROI`; `+2,82 %` OOS)** — una diferencia de **`+13,25 unidades`** sobre exactamente los mismos lotes.
  - El 29-dic (`B-140`), `PLAYER_ON_TARGET` (`Jack Moylan @1.41`, `coste_pct = 9,3 %`) se coló como `RESPALDO` jugable.
- **Problema que resuelve:** Alinea la selección del pick principal y del #1 de lote con la rentabilidad esperada real (descontando el margen comercial `coste_pct`) en lugar de maximizar probabilidad bruta aparente en derivados caros, y cierra el agujero de props individuales en el carril principal.
- **Cambio concreto:**
  1. **En `backup_pick.py` (elegibilidad del pick principal):**
     - Prohibir cualquier `market_family` con prefijo `PLAYER_` en `RESPALDO` (igual que `SECUNDARIO_PROP_NO_GOLEADOR` en `paper_pick_rules.py`).
     - Elevar el piso general de `RESPALDO` a **`1.36`**, permitiendo una única excepción en `1.30–1.35`: **sólo mercados estándar (`1X2`, `DOUBLE_CHANCE`, `DNB`, `ASIAN_HANDICAP`, `GOALS_FT`) donde `coste_pct <= 5,5 %` Y exista referencia directa de Pinnacle con `pinnacle_ev >= -0.010`** (esto conserva favoritos súper-eficientes como `Bayern @1.32` cuando Pinnacle da `72,9 %`, y bloquea el 100 % de los derivados Kambi/Bwin caros como `marca en ambas partes: No @1.34`, `gana sin recibir: No @1.31`, `Multigol 2-5 @1.35` o `1.ª parte @1.30–1.33`).
     - Exigir un suelo de eficiencia de precio **`EV_conservador = p_conservadora * cuota - 1 >= -0.045`** y **`coste_pct <= 8,5 %`**. Si ningún contrato del encuentro cumple estas condiciones, el encuentro debe cerrar limpiamente en **`NO_BET` sin `RESPALDO`** (permitiendo `respaldo: null`).
  2. **En `pick_ranking.py` (ordenación del lote):**
     - Usar `backup_pick.motor_signal(row)` para no castigar favoritos con `DIVERGENCIA_MOTOR_MERCADO`.
     - Eliminar `FAMILIA_EN_VERDE / FAMILIA_EN_ROJO` calculado *in-sample* (o calcularlo estrictamente con ventana histórica anterior al kickoff).
     - Ordenar los picks jugables del lote por **`Score_EV = 100 * (p_conservadora * cuota - 1) + 10 * p_conservadora + bonus_pinnacle_corners`**, donde `p_conservadora` usa `pinnacle_p_fair` si existe o `p_anchor_mercado` + `min(0, context_pp)`.
     - En `picks-ranking-report`, reportar siempre la discriminación **dentro de `RESPALDO`** (#1 del lote vs #2..#k del mismo lote), nunca mezclando con `@3.18` goleadores.
- **Componente afectado:** `bet_engine/context/backup_pick.py`, `bet_engine/ledger/pick_ranking.py` y `prematch_hour_batch.py` (`_main_pick_preselection_lines` para que la nueva preselección del 30-dic aplique desde el inicio estos mismos criterios de `coste_pct` y cuota `>= 1.36`).
- **Posibles efectos secundarios:** Reducirá en un `~20–25 %` el número de encuentros con `RESPALDO` forzado (convirtiendo partidos sin precio limpio como `R-35, R-36, R-45` en `NO_BET`), sin reducir apenas la actividad a nivel **lote** (ya que en lotes de 3–15 partidos casi siempre existe al menos un encuentro con mercado líquido `1.38–1.65` y `coste_pct` bajo, como `Tottenham–Brighton @1.44` en `B-140`).
- **Cómo comprobar que mejora el motor:** Comparación *walk-forward* ya ejecutada en esta auditoría (`TRAIN < 21-dic`: `#1` sube de `-4,92 %` a `+28,58 % ROI`; `OOS >= 21-dic`: `#1` sube de `-38,45 %` a `+2,82 % ROI`) + seguimiento prospectivo en los próximos 30 lotes bloqueados en `batch_first_picks`.

---

### PRIORIDAD P1 — Mejoras Importantes en Calidad Analítica, Coherencia Táctica e Información Previa

#### **P1.1 — Regla de Coherencia Veto → Selección (Eliminación de la Falacia del Veto Asimétrico)**
- **Evidencia que la justifica:** **9 derrotas en `RESPALDO` (`-9,00 u`)** (`R-02, R-10, R-25, R-32, R-33, R-35, R-36, R-38, R-41`), varias en apuestas reales, donde el analista desmontó una tesis en `veto_reasons` y acto seguido eligió en `RESPALDO` un contrato primo que moría por exactamente el mismo factor estructural.
- **Problema que resuelve:** Obliga al razonamiento táctico a ser internamente consistente entre lo que descarta y lo que selecciona.
- **Cambio concreto:**
  1. En `tactical_method.py` y `cierre_decision_schema.py`, exigir un campo breve estructurado en `respaldo`: `relacion_con_veto` (`ORTOGONAL` | `INVERSO_DEL_VETO` | `MISMA_DIRECCION_CON_MARGEN`), acompañado de una verificación automática en `research_check.py` / `backup_pick.py`:
     - Si el veto descarta `Over` por falta de gol / bloque cerrado / penaltis directos, **no se permite** `RESPALDO` en `Over` más bajo ni `Multigol 2-5` (`R-02, R-36`).
     - Si el veto descarta `Under` por descanso de titulares del favorito o baja de portero/centrales locales, **no se permite** `RESPALDO` en otro `Under` de techo o de 1.ª mitad (`R-33, R-41`).
     - Si el veto descarta `BTTS Sí` por debilidad ofensiva, sanción o brecha de categoría del equipo $X$, **no se permite** `Equipo X marca: Sí`, `Rival portería a cero: No` ni `Favorito gana sin recibir: No` (`R-10, R-25, R-35`).
- **Componente afectado:** `bet_engine/context/tactical_method.py`, `bet_engine/context/cierre_decision_schema.py`, `bet_engine/context/backup_pick.py`.
- **Posibles efectos secundarios:** Ninguno negativo: canaliza al analista hacia el **inverso coherente** (p. ej., `Maccabi Haifa gana` en `R-41`, `Menos de 2,5/3,5` en `R-36`, `Benfica gana/hándicap` en `R-33`) o hacia un eje ortogonal (`córners`), o a `NO_BET`.
- **Cómo comprobar que mejora el motor:** Re-evaluación sobre los 45 dossiers fallidos y los 91 ganadores: bloquea 8 de las 9 derrotas por veto asimétrico sin bloquear ningún ganador limpio.

---

#### **P1.2 — Alerta Cuantitativa de Regresión xG (`Goles vs xG`), Brecha Inter-Categoría y Estadio Compartido en `match_dossier.py`**
- **Evidencia que la justifica:** `R-40 (Marítimo–Braga: 4 goles reales con 9,66 xG -> 0-2)`, `R-05 (Getafe–Escaldes: 0,7 g/p LaLiga extrapolados a Andorra -> 4-1)`, `R-35 (Bursaspor: 19/20 marcando en categoría inferior -> 2-0)`, `R-38 (Keçiörengücü 2.ª vs Kocaelispor 1.ª -> 2-4)`, `R-37 (Raja–Wydad: split «en casa» 8/8 en estadio compartido -> 3-2)`, `Slovan` y `Craiova` (liga doméstica vs UCL/Europa).
- **Problema que resuelve:** Evita que los analistas traten frecuencias crudas `k/n` como probabilidades estables cuando están distorsionadas por varianza de puntería (`Goles - xG`), cambio de división o ausencia de ventaja real de estadio.
- **Cambio concreto:**
  1. En `bet_engine/context/match_dossier.py`: cuando haya datos de xG en las últimas 5–10 jornadas y `|Goles - xG| >= 2,5` (o ratio `< 0,65` / `> 1,45`), imprimir una etiqueta destacada `ALERTA_REGRESION_XG` junto a las frecuencias `k/n` de goles y hándicaps.
  2. Cuando `home_league_tier != away_league_tier` o competición internacional/Copa cruce equipos sin Elo homogéneo, marcar `MUESTRA_NO_HOMOGENEA_POR_CATEGORIA` sobre las rachas `k/20` del equipo de división inferior.
  3. Cuando ambos clubes compartan `venue_id` en API-Football (derbis de estadio compartido), marcar `SEDE_COMPARTIDA_SIN_VENTAJA_CAMPO` para invalidar splits puros casa/fuera.
- **Componente afectado:** `bet_engine/context/match_dossier.py`.
- **Posibles efectos secundarios:** Dossier ligeramente más explícito (+3 líneas condicionales sólo cuando salta una alerta real); cero ruido en partidos estándar.
- **Cómo comprobar que mejora el motor:** Verificar en fixtures históricos del ledger (`1575586`, `1654398`, `1654407`, `1636417`, `1657501`) que las tres alertas se disparan automáticamente con los datos prepartido existentes en caché.

---

#### **P1.3 — Puerta de Dependencia de XI y Rotación Copera en Cierres `sin-xi` + Libertad de `pivots: []` en Papel**
- **Evidencia que la justifica:**
  - `R-45 (Newport–Shrewsbury 0-0)`: apuesta real perdida tras cerrar `sin-xi` asumiendo a `Kion Etete` como 9 titular (ausente de la convocatoria; su prop secundaria fue `WITHDRAWN`, pero el pick principal quedó vivo).
  - `R-38 (Keçiörengücü–Kocaelispor 2-4)`: apuesta real #1 de lote perdida en cierre `sin-xi` pese a alerta de brote vírico local en Copa.
  - `R-19 (Gaziantep–Beşiktaş)`: ejemplo opuesto donde esperar al refresh `xi-confirmado` permitió ver a `Vlahović` titular y cambiar de un `Under` perdedor a `Beşiktaş 1X2 @ 1.49` ganador.
  - En `paper_pivots` (`-6,76 u`), múltiples filas reconocían `ancla << equilibrio` pero se emitieron por obligación de formato, y `CORNERS_TEAM` firmó `1/9` (`-7,23 u`).
- **Problema que resuelve:** Evita ejecutar dinero real a ciegas en partidos cuya tesis depende de una alineación incierta (especialmente en Copas, alertas médicas o ventanas `< 80 h` entre jornadas) y limpia el ruido de `paper_pivots`.
- **Cambio concreto:**
  1. Conectar las nuevas alertas de dependencia de jugador clave del **30-dic** (`lineup_dependency.py`) con la decisión de ejecución: si un partido se evalúa en `sin-xi` y (a) es competición de Copa nacional / trofeo secundario, o (b) hay `< 80 h` de descanso o alerta médica/virus, o (c) un solo jugador concentra `>= 35 %` de los goles del equipo cuya producción ofensiva se compra, marcar el pick como `PENDIENTE_XI` (no ejecutable en `placed_bets` / `batch_first_picks` hasta el refresh `xi-confirmado`).
  2. En `paper_pick_rules.py`, permitir `pivots: []` cuando ningún mercado alternativo tenga `EV_conservador >= -5 %` y excluir `CORNERS_TEAM` y `RESULT_AT_MINUTE` de los pivotes sugeridos.
- **Componente afectado:** `bet_engine/context/lineup_dependency.py`, `bet_engine/context/backup_pick.py`, `bet_engine/context/paper_pick_rules.py`.
- **Posibles efectos secundarios:** Algunos partidos nocturnos o de Copa no entrarán en `batch_first_picks` en el cierre anticipado de madrugada/mañana y esperarán al refresh `T-45'` con XI confirmado.
- **Cómo comprobar que mejora el motor:** Retrospectivamente evita `R-38` y `R-45` (dos de las 10 derrotas reales, `+2,00 u`) sin afectar a partidos de liga con plantillas estables.

---

### PRIORIDAD P2 — Optimizaciones Estadísticas de Raíz y Estandarización de Agentes

#### **P2.1 — Sustituir el Estimador Aditivo en `distributions.py:616` por Interacción Multiplicativa Log-Lineal (Poisson / Dixon-Coles) con Ajuste de Fuerza de Rival**
- **Evidencia que la justifica:** Teorema S-01 verificado en **839 partidos / 145.077 observaciones**: `0.55 * own_shrunk + 0.45 * opp_shrunk` con `shrink_k = 8` es la causa raíz común de la compresión de favoritos, el `+10,1 pp` de sesgo en `BTTS Sí` y el `+16,1 pp` de sesgo en `Under 3.5` ante favoritos `< 1.45`.
- **Problema que resuelve:** En lugar de silenciar permanentemente al motor cuantitativo mediante listas negras, corrige la matemática subyacente para que el motor pueda volver a aportar una segunda opinión calibrada en goles, tiros y splits por equipo.
- **Cambio concreto:**
  1. En `bet_engine/modeling/distributions.py`: reemplazar la media convexa aditiva por tasas multiplicativas $\lambda_H = \mu_H \cdot (\tilde{a}_H / \mu_H) \cdot (\tilde{d}_A / \mu_H)$ y $\lambda_A = \mu_A \cdot (\tilde{a}_A / \mu_A) \cdot (\tilde{d}_H / \mu_A)$ (usando las tasas ya ajustadas por fuerza de calendario de `opponent_strength.py` con encogimiento empírico separado por métrica: menor `shrink_k ~ 4–5` para goles/xG y correlación de marcador bajo $\rho \approx -0,10$ de Dixon-Coles para `0-0, 1-0, 0-1, 1-1`).
  2. Mantener el motor nuevo en **modo *shadow*** (paralelo, sin activar `+DATOS` ni `ANCHOR_MODEL` fuera de `CORNERS_TOTAL`) hasta demostrar mejora de Brier *out-of-sample* frente a `p_market_fair_open` con IC 95 % estrictamente negativo.
- **Componente afectado:** `bet_engine/modeling/distributions.py`, `bet_engine/modeling/opponent_strength.py`.
- **Posibles efectos secundarios:** Al ejecutarse primero en *shadow* tras aplicar P0.1, el riesgo operativo en producción es **cero**.
- **Cómo comprobar que mejora el motor:** Backtest temporal *walk-forward* sobre los 839 partidos liquidados del ledger midiendo: (a) desaparición del sesgo `+10,1 pp` en `BTTS` (`fav < 1.45`); (b) desaparición del sesgo `+16,1 pp` en `Under 3.5` (`fav < 1.45`); (c) Brier score vs `p_market_fair_open` por familia.

---

#### **P2.2 — Auditoría y Homogeneización de Agentes Analistas (`claude_code` vs `gemini_carbon`) y Priorización de Research Profundo**
- **Evidencia que la justifica:**
  - `claude_code` en `RESPALDO`: **`43/54` (`79,6 %`), `+7,14 u` (`+13,22 % ROI`)**.
  - `gemini_carbon` en `RESPALDO`: **`19/30` (`63,3 %`), `-3,49 u` (`-11,63 % ROI`)**, concentrando la mayor inflación de `context_pp` y la mayor propensión a derivados `1.32–1.38`.
  - Research `gemini` Deep Research (`40,2` citas): **`71,9 %` (`+1,7 % ROI`, `n=57`)** vs `deepseek` (`3,3` citas): **`65,5 %` (`-8,5 % ROI`, `n=29`)** y `perplexity`: **`50,0 %` (`-32,4 % ROI`, `n=8`)**.
- **Problema que resuelve:** Reduce la varianza de calidad entre lotes causada por qué LLM cierra el partido y qué motor hizo la búsqueda previa.
- **Cambio concreto:**
  1. Priorizar `gemini` Deep Research como proveedor primario de investigación cualitativa siempre que haya cuota/tiempo disponible, relegando resúmenes cortos (`< 5` citas) a modo sin empuje contextual.
  2. Tras implantar P0.2 y P0.3 (que neutralizan automáticamente los dos vicios principales de `gemini_carbon`: `+pp` altos y derivados `<= 1.35`), medir en los siguientes 40 cierres si la brecha entre `gemini_carbon` y `claude_code` converge; mientras tanto, preferir `claude_code` para el cierre ejecutivo de lotes con apuesta real.
- **Componente afectado:** Orquestación de lote (`prematch_hour_batch.py`) y configuración de analista/research.
- **Posibles efectos secundarios:** Mayor latencia o consumo de cuota si todos los cierres recaen en un único proveedor; mitigado aplicando las restricciones objetivas P0.2/P0.3 en código Python (independientes del LLM).
- **Cómo comprobar que mejora el motor:** Seguimiento quincenal en `tools/ledger_cli.py analysts-report` y `research-sources-report` fuera de muestra.

---

### PRIORIDAD P3 — Experimentos Controlados y Oportunidades Futuras

#### **P3.1 — Experimento Prospectivo en `PLAYER_SCORER` con Confirmación de XI Oficial**
- **Evidencia que la justifica:** Dentro de `PICK_SECUNDARIO`, **`PLAYER_SCORER` acumula `24/57` aciertos (`42,1 %` a cuota media `~3.10`), `+7,19 unidades` (`+12,6 % ROI`) y CLV positivo (`+2,6 %` global en secundarios)**, combinando muy bien el detector de rol/minutos (`TITULAR_SOLIDO`, lanzador de penaltis, `DUELO_CALIENTE` de `player_role_zone.py`) con bajas defensivas específicas del rival.
- **Problema que resuelve:** Aprovecha el único nicho de cuota alta donde el cruce datos + táctica + XI ha mostrado generación real de alfa y CLV positivo, sin mezclar con el carril conservador `RESPALDO`.
- **Cambio concreto:** Mantenerlo en papel hasta alcanzar `n = 120` picks liquidados **exclusivamente con XI oficial confirmado (`TITULAR`) y `p_motor > p_precio_sin_margen + 3 pp`**; si sostiene `ROI > +5 %` y `CLV > +1,5 %` en `n >= 120`, habilitar un micro-carril independiente con stake fraccional (`0,25 u – 0,33 u` ajustado por varianza Kelly fraccional).
- **Componente afectado:** `bet_engine/context/paper_pick_rules.py` y evaluación en `ledger_cli.py`.
- **Posibles efectos secundarios:** Mayor volatilidad por cuota media `~3.00` si se usara stake plano `1 u` (por eso sólo debe evaluarse con stake inversamente proporcional a `cuota - 1`).
- **Cómo comprobar que mejora el motor:** Test fuera de muestra de `n = 65` picks adicionales post-XI con métricas de CLV frente a cierre y bootstrap del ROI.

---

#### **P3.2 — Reapertura Condicional de un Carril de Valor Colectivo (`1.65–2.30`) Anclado a Divergencia Real con Pinnacle o Movimiento Post-XI**
- **Evidencia que la justifica:** El carril `PICK_LLM` actual debía congelarse porque dependía de `context_pp` subjetivos y anclas `MODELO` sesgadas (`BTTS`). Sin embargo, en el ledger existen pivotes en mercados líquidos (`1.55–2.05`, p. ej. `EUROPEAN_HANDICAP_1X2` `6/7 = +2,73 u`, `CORNERS_MOST` `10/15 = +0,87 u`, o arbitrajes blando-vs-afilado cuando Bwin/YoSports tarda en ajustar frente a Pinnacle tras publicarse el XI) con fundamento económico real.
- **Problema que resuelve:** Evita que el sistema quede encajonado permanentemente sólo en cuotas `1.36–1.60` cuando aparece una ineficiencia de precio objetiva y medible en cuotas `1.65–2.25`.
- **Cambio concreto:** Diseñar un experimento en papel `VALOR_AFILADO` que sólo se dispare cuando: (a) `pinnacle_ev >= +2,5 %` con captura de Pinnacle `< 15 min` de antigüedad, **o** (b) cambio estructural verificado en el XI oficial (`xi-confirmado`) capturado *antes* de que la casa recreativa mueva su cuota (`price_captured_before_confirmed_xi` equivalente pre-ajuste) y `context_factors` auditados.
- **Componente afectado:** Módulo experimental en `ledger/llm_pivots.py` (sólo papel inicialmente).
- **Posibles efectos secundarios:** Ninguno sobre la banca real mientras opere en carril experimental separado.
- **Cómo comprobar que mejora el motor:** Medición de **CLV (Closing Line Value)** sistemático `> +2,0 %` y Brier frente a cierre de Pinnacle en `n >= 100` candidatos antes de autorizar capital real.

---

## 3. Resumen de Verificación Retrospectiva *Walk-Forward* de las Mejoras P0

Para garantizar que las propuestas **P0.1 + P0.2 + P0.3** no son producto de *overfitting* sobre toda la muestra, se dividió cronológicamente la época activa en un tramo de diseño **`TRAIN (< 2026-12-21)`** y un tramo estrictamente posterior **`OUT-OF-SAMPLE TEST (>= 2026-12-21)`**:

| Métrica Evaluada | Sistema Actual (`TRAIN < 21-dic`) | Propuesta P0 (`TRAIN < 21-dic`) | Sistema Actual (`OOS >= 21-dic`) | Propuesta P0 (`OOS >= 21-dic`) |
| :--- | :---: | :---: | :---: | :---: |
| **Todos los `RESPALDO` elegibles** | `67/92` (`72,8 %`), `+3,51 u` (`+3,82 % ROI`) | **`46/62` (`74,2 %`), `+5,19 u` (`+8,37 % ROI`)** | `24/38` (`63,2 %`), `-4,26 u` (`-11,21 % ROI`) | **`13/18` (`72,2 %`), `+1,00 u` (`+5,56 % ROI`)** |
| **Selección #1 de cada Lote Multi-Pick** | `18/26` (`69,2 %`), `-1,28 u` (`-4,92 % ROI`) | **`23/26` (`88,5 %`), `+7,43 u` (`+28,58 % ROI`)** | `5/11` (`45,5 %`), `-4,23 u` (`-38,45 % ROI`) | **`8/11` (`72,7 %`), `+0,31 u` (`+2,82 % ROI`)** |
| **Brier Score del #1 de Lote** | `0.2085` | **`0.1513`** | `0.3165` | **`0.1940`** |

**Conclusión de validación:** Las tres correcciones P0 (limpiar empujes sesgados del modelo aditivo, impedir que `context_pp > 0` infle probabilidades y ordenar/filtrar por valor conservador neto de margen fuera de la trampa `<= 1.35`) **mejoran simultáneamente el Brier, la tasa de acierto y el ROI tanto en el periodo inicial como en el periodo fuera de muestra**, transformando un tramo reciente de fuertes pérdidas (`-11,2 %` global / `-38,5 %` en el #1 de lote) en rentabilidad positiva (`+5,6 %` global / `+2,8 %` en el #1 de lote) con menor complejidad que el sistema actual.
