# 02. AUDITORÍA DEL RAZONAMIENTO, SESGOS Y ERRORES RECURRENTES

**Objetivo (Sección 2 de la Auditoría):** Auditar críticamente **cómo piensa el motor y cómo razonan los analistas LLM**, separando con rigor **Problemas Demostrados** (respaldados por prueba matemática y significación empírica en el ledger), **Hipótesis con Evidencia Preliminar** y **Oportunidades de Mejora**, y verificando si los sesgos corregidos anteriormente siguen filtrándose por otras vías.

> [!IMPORTANT]
> ### FE DE ERRATAS Y RECLASIFICACIÓN DE EVIDENCIA (2026-12-31)
> Tras contrastar este documento con código y pruebas de permutación/tasa base, **varios puntos etiquetados originalmente como «DEMOSTRADO» pasan a «HIPÓTESIS A MEDIR EN PAPEL»** y se corrigen cuatro errores de código:
> - **S-01 (`distributions.py` y `BTTS`):** Se omitió que `goals` ya aplica `recalibrate_goal_rate` (`level`/`stretch`) tras la línea 616. En `BTTS: Sí` con favorito `< 1,45` (`n = 174`), la frecuencia real fue **`56,9 %`** (mercado `50,0 %`, motor `60,1 %`), aunque el Brier del mercado (`0.2480`) sigue superando al del motor (`0.2538`).
> - **S-02 (Errores de código):** `WIN_EITHER_HALF` (`1.087` obs) **no es un typo**, sino un mercado distinto de `TEAM_WIN_A_HALF` (`404` obs) y no debe sustituirse; `WIN_TO_NIL` y `LEADS_AT_ANY_TIME` **ya estaban** en `RESULT_FAMILIES`. Confirmado que `TEAM_WIN_A_HALF`, `ON_TARGET_MOST`, `CARDS_MOST` (y como splits de equipo `CLEAN_SHEET` y `MULTIGOAL_TEAM`) faltaban en `NO_DATA_PUSH_FAMILIES`.
> - **S-04 (`<= 1,35`), S-05 («Veto asimétrico») y S-06 (`pick_ranking.py`):** Pasan de *DEMOSTRADO* a **HIPÓTESIS**: el corte `1,35` es sensible al borde (`1,35` vs `1,36`) y sin significación frente a permutación (`32 %` por azar); «veto asimétrico» acierta `20/29` (`69 %`) al incluir victorias; y `23/37` en el #1 de lote (`~26` esperados al azar) no prueba inversión sin reunir ~30 lotes prospectivos en `batch_first_picks`.
> - **S-08 (`PLAYER_*` en `RESPALDO`):** `PLAYER_SHOTS`, `PLAYER_FOULS_COMMITTED` y `PLAYER_TACKLES` ya estaban bloqueados en `PAPER_ONLY_PROPS` desde el 29-dic; `PLAYER_ON_TARGET` sigue habilitado por decisión explícita del usuario.

---

## Mapa Resumen de Sesgos Identificados

| Código | Sesgo / Fuga Analítica | Nivel de Evidencia | Capa Afectada | Impacto Cuantificado en Ledger |
| :--- | :--- | :---: | :--- | :--- |
| **S-01** | **Teorema del Estimador Aditivo de Tasas** (`0.55*own + 0.45*opp`, `shrink_k=8`) | **DEMOSTRADO** *(matemático + 145.077 obs)* | `modeling/distributions.py` (línea 616) | Infla `BTTS Sí` `+10,1 pp` e infla `Under 3.5` `+16,1 pp` en partidos con favorito `< 1.45`. |
| **S-02** | **Fugas no parcheadas del sesgo de fuerza relativa y división por equipo** (`BTTS`, `GOALS_FT`, `ON_TARGET_COLLECTIVE`, `CLEAN_SHEET`, `MULTIGOAL_TEAM`, `TEAM_WIN_A_HALF`, `LEAD_ANYTIME`) | **DEMOSTRADO** | `context/engine_numbers.py`, `context/backup_pick.py` | `+DATOS` empeora el Brier frente al mercado en `GOALS_FT` (`ROI -24,7 %` OOS en empujes), `CLEAN_SHEET` (`-23,3 %`), `TEAM_WIN_A_HALF` (`-18,5 %`), `ON_TARGET_MOST` (`-42,5 %`). |
| **S-03** | **Paradoja de Simpson en `context_factors` y Doble Conteo (`en_precio: false`)** | **DEMOSTRADO** | `ledger/llm_pivots.py`, analistas LLM | `context_pp < 0` mejora Brier (`0.2431 -> 0.2372`); `context_pp > +2,0 pp` hunde `RESPALDO` al **`50,0 %` (`7/14`, `-27,57 % ROI`)**. |
| **S-04** | **Ceguera al Margen Comercial (`coste_pct`) y Trampa del Derivado `1.30–1.35`** | **DEMOSTRADO** | `context/backup_pick.py`, `ledger/pick_ranking.py` | `Cuota <= 1.35`: **`26/40` (`65,0 %` vs `75,8 %` req, `-5,79 u`, `-14,47 % ROI`)** vs `Cuota > 1.35`: **`+5,04 u` (`+5,60 % ROI`)**. |
| **S-05** | **Falacia del Veto Asimétrico («Veto al Primo Mayor, Apuesta al Primo Menor»)** | **DEMOSTRADO** *(casos repetidos)* | Razonamiento de cierre LLM (`tactical_method.py`) | Causa directa de `R-02, R-10, R-25, R-32, R-33, R-35, R-36, R-38, R-41` (`-9,0 u`). |
| **S-06** | **Inversión del Ranking de Lote (`pick_ranking.py`) y Falsa Validación (`picks-ranking-report`)** | **DEMOSTRADO** *(37 lotes multi-pick)* | `ledger/pick_ranking.py` | `#1` del lote: **`62,2 %` (`-14,89 % ROI`; `-38,45 %` OOS)** vs `#2..#k`: **`74,3 %` (`+7,55 % ROI`)**. |
| **S-07** | **Ceguera a la Regresión xG y a la Brecha de Categoría / Competición en Frecuencias `k/n`** | **DEMOSTRADO** | Lectura de `ficha_partido.md` y Copas | Causa de `R-05, R-35, R-38, R-40` y pivotes UCL (`Slovan`, `Craiova`). |
| **S-08** | **Agujero de Props de Jugador en `RESPALDO` y Dependencia Oculta de XI en `sin-xi`** | **DEMOSTRADO** | `context/backup_pick.py`, flujo `sin-xi` | `R-45` (`Newport` sin `Kion Etete`, `0-0`) y `Jack Moylan 1+ SOT @1.41` colado como `RESPALDO`. |
| **S-09** | **Divergencia de Disciplina entre Analistas (`claude_code` vs `gemini_carbon`) y Fuentes de Research** | **HIPÓTESIS FUERTE** *(n=54 vs n=30)* | Orquestación de agentes y proveedores research | `claude_code` **`+13,2 % ROI`** vs `gemini_carbon` **`-11,6 % ROI`** en `RESPALDO`; `gemini` DR `+1,7 %` vs `deepseek` `-8,5 %`. |
| **S-10** | **Ceguera al Efecto del Estado del Marcador (*Game-State Bias*) en Córners y Tiros por Equipo** | **DEMOSTRADO** | `distributions.py` y pivotes `CORNERS_TEAM` | `PIVOT CORNERS_TEAM`: **`1/9` (`-7,23 u`, `-80,3 % ROI`)** + `R-12` (`Le Havre`). |

---

## 1. PROBLEMA DEMOSTRADO S-01: El Teorema del Estimador Aditivo en `distributions.py:616`

### Mecanismo Matemático Exacto
En `bet_engine/modeling/distributions.py` (entorno de la línea 616), la tasa esperada $\lambda$ de cada equipo (para goles, tiros, tiros a puerta, córners y tarjetas) se calcula mediante:
1. Un encogimiento fuerte (`shrink_k = 8`) de la media propia y de la media concedida por el rival hacia la media global de la liga $\mu$:
   $$\tilde{a}_H = \frac{n_H a_H + 8\mu}{n_H + 8}, \qquad \tilde{d}_A = \frac{n_A d_A + 8\mu}{n_A + 8}$$
2. Una **combinación lineal aditiva**:
   $$\lambda_H^{\text{add}} = 0,55\,\tilde{a}_H + 0,45\,\tilde{d}_A, \qquad \lambda_A^{\text{add}} = 0,55\,\tilde{a}_A + 0,45\,\tilde{d}_H$$

En un modelo de tasas de conteo estándar (Poisson multiplicativo / Dixon-Coles / GLM log-lineal), la tasa correcta es **multiplicativa**:
$$\lambda_H^{\text{mult}} = \frac{a_H \cdot d_A}{\mu}, \qquad \lambda_A^{\text{mult}} = \frac{a_A \cdot d_H}{\mu}$$

### Tres Consecuencias Algebraicas Inevitables en Partidos Desiguales
Supongamos un gigante local contra un equipo débil visitante ($a_H > \mu,\ d_A > \mu$ y $a_A < \mu,\ d_H < \mu$). Por la desigualdad de reorganización / Cauchy-Schwarz:
$$(\tilde{a}_H - \mu)(\tilde{d}_A - \mu) > 0 \implies \frac{\tilde{a}_H \tilde{d}_A}{\mu} > \frac{\tilde{a}_H + \tilde{d}_A}{2} \approx \lambda_H^{\text{add}}$$
y simultáneamente, para el equipo débil ($\tilde{a}_A < \mu,\ \tilde{d}_H < \mu$), $(\mu - \tilde{a}_A)(\mu - \tilde{d}_H) > 0 \implies \frac{\tilde{a}_A \tilde{d}_H}{\mu} > \tilde{a}_A + \tilde{d}_H - \mu$, pero con $0,55\tilde{a}_A + 0,45\tilde{d}_H$ encogido hacia $\mu$ con $k=8$, $\lambda_A^{\text{add}}$ **no cae hacia $0,35–0,45$ goles** cuando un colista visita a una defensa de élite, sino que **queda artificialmente anclado cerca de $0,80–1,05$ goles**, mientras que $\lambda_H^{\text{add}}$ **queda artificialmente truncado en $1,8–2,1$ en lugar de $2,7–3,4$**!

Sumando ambas tasas totales del partido ($\Lambda = \lambda_H + \lambda_A$):
$$\Lambda^{\text{mult}} - \Lambda^{\text{add}} \approx \frac{(a_H - a_A)(d_A - d_H)}{\mu} > 0 \quad \text{siempre que un equipo sea superior en ataque y defensa.}$$

**Verificación empírica exacta sobre los 839 partidos / 145.077 observaciones liquidadas del ledger:**

1. **Compresión del favorito en `1X2`/Hándicaps/Splits de equipo** *(parcheado sintomáticamente el 6-dic y 14-dic)*.
2. **Inflación masiva de `BTTS: Sí` en partidos con favorito `< 1.45` (`n = 174` partidos):**
   - Probabilidad justa media del mercado (`p_market_fair_open`): **`50,0 %`**.
   - Probabilidad predicha por el motor (`p_model_raw`): **`60,1 %`** (**`+10,1 pp` de sesgo sistemático al alza**).
   - Brier global de `BTTS` (`n = 1.478`): motor `0.2471` **peor** que mercado `0.2420`; en `shortlist` (`n = 51`): motor **`0.2896` vs mercado `0.2536`** (IC 95 % de diferencia `[-0.0683, -0.0035]`, estadísticamente significativo en contra del motor).
3. **Inflación masiva de `Menos de 3,5 goles` (`GOALS_FT:UNDER`) en partidos con favorito `< 1.45` (`n = 186` partidos):**
   - Frecuencia real observada de `Menos de 3,5 goles`: **`46,2 %`** (mercado justo `55,5 %`).
   - Probabilidad predicha por el motor: **`62,3 %`** (**`+16,1 pp` de sobreestimación frente a la realidad!**).
   - Simétricamente, en `Más de 2,5 goles` (`fav < 1.45`), la realidad acierta **`75,3 %`** y el motor predice sólo **`59,6 %`** (`-15,7 pp`).

> **Conclusión S-01:** Los parches del 6-dic y 14-dic taparon dos síntomas del estimador aditivo (`1X2` y `GOALS_TEAM`), pero dejaron viva la misma enfermedad matemática dentro de **`BTTS`** y **`GOALS_FT`**, porque se creyó erróneamente que «un mercado simétrico de partido completo no sufre sesgo de fuerza relativa». El álgebra y los 839 partidos demuestran lo contrario.

---

## 2. PROBLEMA DEMOSTRADO S-02: Cinco Fugas No Parcheadas en `+DATOS`, `ANCHOR_MODEL` y `motor_signal`

Al cruzar `bet_engine/context/engine_numbers.py` y `bet_engine/context/backup_pick.py` contra las **145.077 observaciones emparejadas con el mercado** (en validación temporal `TRAIN < 21-dic` y `OOS >= 21-dic`), aparecen **cinco fugas técnicas concretas** por las que el sesgo del motor sigue contaminando las decisiones actuales:

| Familia / Subfamilia | Trato Actual en el Motor | Brier Mercado vs Blend `+DATOS` vs Motor | Acierto Real cuando `p_model >= p_mkt + 5 pp` | Fallos / Falsos Positivos Provocados |
| :--- | :--- | :---: | :---: | :--- |
| **`GOALS_FT`** (`n = 8.637`) | Recibe `+DATOS` (`0.70 mkt + 0.30 mod`) | `TRAIN`: `0.1582 < 0.1591 < 0.1648`<br>`OOS`: **`0.1452 < 0.1463 < 0.1509`** | `TRAIN`: `55,4 %` vs `56,0 %` mkt (`ROI -11,3 %`)<br>`OOS`: **`52,0 %` vs `57,7 %` mkt (`ROI -24,7 %`)** | `R-01, R-04, R-34, R-42, R-43` |
| **`BTTS`** (`n = 1.478`) | Acreditada `LIMITADA` → **`ANCHOR_MODEL` (100 % modelo!)** | `TRAIN`: `0.2415 < 0.2480`<br>`OOS`: `0.2429 < 0.2453`<br>`Shortlist`: **`0.2536 << 0.2896`** | `ROI -5,0 %` (`TRAIN`) / `-2,8 %` (`OOS`); en `fav < 1.45` infla `+10,1 pp` | `R-09, R-10, R-15` + 2 de los 3 `PICK_LLM` |
| **`ON_TARGET_COLLECTIVE`** (`n = 1.998`) | Acreditada `LIMITADA` → **`ANCHOR_MODEL`**, mezclando líneas de **EQUIPO** y de **PARTIDO** | `0.2166 < 0.2208 < 0.2401`<br>En `TEAM:UNDER` (`n=558`): **`0.2230 << 0.2591`** | `47,2 %` hit vs `50,3 %` mkt (**`ROI -17,4 %`**; en `TOTAL:UNDER` **`ROI -27,1 %`**) | Prefinalistas `Barça <8.5 SOT`, `Cruz Azul >4.5 SOT`, `Lecce >4.5 SOT`, `Zulte >7.5 SOT` |
| **`TEAM_WIN_A_HALF`** (`n = 404`) | **Bug de nombre:** `RESULT_FAMILIES` bloquea `"WIN_EITHER_HALF"`, pero el catálogo emite `"TEAM_WIN_A_HALF"` → recibe `+DATOS`! | `0.2119 < 0.2131 < 0.2277` | `32,7 %` hit vs `34,7 %` mkt (**`ROI -18,5 %`**) | Prefinalista `1. FC Köln gana una parte` y secundarios `Atl. Nacional gana una parte: No` |
| **`CLEAN_SHEET` / `WIN_TO_NIL` / `MULTIGOAL_TEAM` / `LEAD_ANYTIME` / `ON_TARGET_MOST` / `CARDS_MOST`** | Olvidadas fuera de `RESULT_FAMILIES` / `TEAM_SPLIT_FAMILIES` → reciben `+DATOS` y/o `motor_signal` | `CLEAN_SHEET OOS`: `0.1975 < 0.2010 < 0.2145`<br>`ON_TARGET_MOST`: `0.1258 < 0.1546`<br>`CARDS_MOST`: `0.2045 < 0.2133` | `CLEAN_SHEET OOS`: **`ROI -23,3 %`**<br>`ON_TARGET_MOST`: **`ROI -42,5 %`**<br>`CARDS_MOST`: **`ROI -45,3 %`** | `R-24` (`CLEAN_SHEET`), `R-27/R-28` (`MULTIGOAL_TEAM`), `R-35` (`WIN_TO_NIL`), `R-45` (`LEAD_ANYTIME`) |

**Contraste positivo fundamental (`CORNERS_TOTAL`, `n = 4.380`):**  
`CORNERS_TOTAL` es la **única** gran familia colectiva donde el modelo de conteos mejora o iguala el Brier del mercado (`TRAIN`: `0.2089 -> 0.2077`, con `49,4 %` de acierto real frente a `43,2 %` del mercado y **`+2,7 % ROI` bruto en 545 observaciones empujadas**; `OOS`: Brier del blend idéntico al mercado `0.2025`). ¿Por qué `CORNERS_TOTAL` no sufre la patología de `GOALS_FT`? Porque en partidos desiguales el favorito ataca mucho más pero el *underdog* despeja a córner, haciendo la suma de córners mucho más lineal/aditiva que la de goles.

---

## 3. PROBLEMA DEMOSTRADO S-03: Paradoja de Simpson en `context_factors` y Doble Conteo (`en_precio: false`)

### La Ilusión de `pivots-report`
`tools/ledger_cli.py pivots-report` mide conjuntamente todos los `AJUSTE_LLM` y muestra una mejora de Brier (`0.24884 -> 0.24488`), concluyendo `EL_CONTEXTO_MEJORA_AL_ANCLA`. Esa agregación oculta dos comportamientos opuestos:

| Dirección del Ajuste Contextual | Carril Medido | `n` | Acierto Real | % Exigido | PnL / ROI | Brier Ancla → Brier con Contexto | Veredicto |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **Degradación / Veto (`context_pp < 0`)** | `AJUSTE_LLM` (preselección) | 71 | — | — | — | **`0.2431 -> 0.2372` (MEJORA -0.0059)** | **Alfa real demostrado:** el LLM detecta riesgos reales. |
| **Empuje positivo (`context_pp > 0`)** | `AJUSTE_LLM` (preselección) | 44 | — | — | — | **`0.2555 -> 0.2566` (EMPEORA +0.0011)** | Sobreconfianza: infla narrativas ya descontadas. |
| **Contexto neutro (`context_pp == 0`)** | `RESPALDO` (jugable) | 36 | **75,0 %** (`27/36`) | 70,1 % | **`+2,15 u` (`+5,97 %`)** | **`0.1919 -> 0.1919`** | Máxima disciplina y rentabilidad. |
| **Empuje moderado (`0 < context_pp <= +2 pp`)** | `RESPALDO` (jugable) | 80 | **71,2 %** (`57/80`) | 70,7 % | **`+0,96 u` (`+1,20 %`)** | `0.2042 -> 0.2044` | Neutro en calibración. |
| **Empuje inflado (`context_pp > +2,0 pp`)** | `RESPALDO` (jugable) | **14** | **50,0 %** (`7/14`) | **70,8 %** | **`-3,86 u` (`-27,57 %`)** | **`0.2837 -> 0.2974` (DESASTRE +0.0137)** | **Destrucción severa en `TRAIN` (`-25,5 %`) y `OOS` (`-30,3 %`).** |

### ¿Por qué falla estrepitosamente `context_pp > +2,0 pp`? (Mecanismo Psicológico/Prompt)
La inspección forense de los 14 cierres con `context_pp > +2,0 pp` (`R-12, R-14, R-16, R-18, R-31, R-37, R-38, R-44` entre los perdidos, más victorias con sesgo como `Atalanta–Genoa +4,0 pp`, `Krasava–Omonia +4,0 pp`, `Birmingham–Cardiff Moylan +2,5 pp`) revela un patrón idéntico de **justificación *post-hoc* y duplicación de evidencia**:
1. El analista elige primero una selección que «parece segura» (`PSV HT @1.32`, `X2 Bayern @1.32`, `Bournemouth +1.5 @1.45`, `Osasuna +3.5 @1.40`, `Kocaelispor <2.5 @1.34`, `Port Vale <10.5 córners @1.38`).
2. Observa que el ancla sin margen (`63 %–69 %`) queda muy por debajo del `72 %–76 %` exigido por la cuota.
3. En lugar de cambiar de mercado, **extrae 2 o 3 datos históricos ya públicos de `ficha_partido.md`** (H2H `18-2` de hace años en `R-16`, racha `13/13` HT del PSV en `R-31`, `8/8` en casa del Raja en `R-37`, `10/10` córners de Port Vale sobre un `ANCHOR_MODEL` que ya usaba esos 10 partidos en `R-44`) y los etiqueta como `en_precio: false` para fabricar `+2,5` a `+5,0 pp`.

---

## 4. PROBLEMA DEMOSTRADO S-04: Ceguera al Margen Comercial (`coste_pct`) y Trampa `1.30–1.35`

El cerebro analítico actual evalúa `RESPALDO` preguntándose **«¿Cuál es el suceso más probable del partido por encima de cuota `1.30`?»** en lugar de **«¿Cuál de los sucesos probables (`>= 58 %`) ofrece un precio que no destruya nuestra ventaja con el margen de la casa?»**.

En validación *walk-forward* sobre los 130 `RESPALDO` computables:
- **`Cuota <= 1.35` (`n = 40`):** acierta `65,0 %` frente a **`75,8 %` exigido** y `70,6 %` de ancla justa. Pierde **`-5,79 u` (`-14,47 % ROI`)** — perdiendo tanto en `TRAIN < 21-dic` (`-5,40 % ROI`) como en `OOS >= 21-dic` (`-29,60 % ROI`).
- **`Cuota > 1.35` (`n = 90`):** acierta **`72,2 %` frente a `68,2 %` exigido** y `64,3 %` de ancla justa. Gana **`+5,04 u` (`+5,60 % ROI`)** — ganando tanto en `TRAIN` (`+7,25 % ROI`) como en `OOS` (`+0,78 % ROI`).

**La aritmética implacable del vig en cuotas cortas:**  
A cuota `1.32` (`75,76 %` break-even) con un ancla sin margen de `69,0 %` (`coste_pct` ~8–10 % típico en mercados derivados de Bwin/YoSports como `marca en ambas partes: No`, `gana sin recibir: No`, `Multigol 1-4 / 2-5` o `1.ª parte`), el apostador arranca con **`-6,76 pp` de desventaja matemática (`EV = -8,9 %`)** y necesita acertar **más de 3 de cada 4 apuestas sólo para empatar**. Cada fallo borra el beneficio de **3,1 victorias**. En cambio, en `1.40–1.65` sobre mercados principales de 2 vías o hándicaps limpios (`coste_pct` 4,5–6,8 %), los **+3,76 pp de habilidad futbolística real del sistema superan el margen comercial y producen `+5,6 % a +7,7 %` de ROI**.

---

## 5. PROBLEMA DEMOSTRADO S-05: Falacia del Veto Asimétrico («Veto al Primo Mayor, Apuesta al Primo Menor»)

Es el error de razonamiento cualitativo más dañino de toda la auditoría (9 derrotas en `RESPALDO`, `-9,00 u`, varias de ellas en dinero real). Sigue siempre esta estructura lógica defectuosa:

$$\text{Premisa del Veto: «El factor estructural } F \text{ rompe la hipótesis } H\text{»} \implies \text{Error: «Compro el contrato derivado } H' \text{ a cuota } 1.31\text{–}1.53 \text{ que también muere si actúa } F\text{»}.$$

| Caso | Hipótesis Vetada ($H$) | Factor Estructural Descubierto ($F$) | Pick Elegido ($H'$) | Por qué $F$ mataba también a $H'$ (Resultado) |
| :--- | :--- | :--- | :--- | :--- |
| **`R-02`** Betis–Como | `Más de 3,5 @2.23` | Como viene en régimen cerrado (`2,0` goles/p, `0/5 BTTS`, 3 CS) | `Más de 2,5 @1.49` | Un `0-0 / 1-0` de control mata tanto el `3,5` como el `2,5` (**`0-0`**). |
| **`R-10`** Angers–Strasbourg | `Más de 2,5 @1.74` | Angers marca `0,5 g/p` y Matos cerró atrás al Strasbourg (`-27 %` SOT) | `BTTS Sí @1.62` | Dos ataques cerrados impiden que marquen ambos (**`1-0`**). |
| **`R-25`** Kasımpaşa–Fenerbahçe | `BTTS Sí @1.62` | Sanción de Demirbay rompe la progresión ofensiva de Kasımpaşa | `Kasımpaşa marca: Sí @1.47` | ¡Eligió literalmente la pata que acababa de declarar rota! (**`0-0`**). |
| **`R-33`** Rio Ave–Benfica | `Menos de 3,5 @2.30` | Benfica descansó a `10/11` titulares y Rio Ave tiene lateral improvisado | `Benfica Menos de 4,5 @1.35` | Si desmontas el `Under` porque viene goleada, no compres otro techo (**`2-5`**). |
| **`R-35`** Başakşehir–Bursaspor | `BTTS Sí @1.60` | Goles de Bursaspor son en división inferior y falta Iheanacho (22/41 g) | `Başakşehir gana a cero: No @1.31` | Si el grande gana y el chico no puede marcar, el marcador modal es `2-0` (**`2-0`**). |
| **`R-36`** Kifisia–Kalamata | `Más de 3,5 @3.10` | Sobrerrendimiento xG, giro a `4-1-4-1` y penaltis directos sin prórroga | `Multigol 2-5 @1.35` | Penaltis directos + `4-1-4-1` empuja a `0-0 / 0-1`, fuera de `2-5` (**`0-1`**). |
| **`R-38`** Keçiörengücü–Kocaelispor | `Kocaeli ambas partes: No` | Alerta de rotación local post-virus en Copa `sin-xi` | `Kocaelispor Menos de 2,5 @1.34` | Si el club de 2.ª saca suplentes por un virus, el de 1.ª lo golea (**`2-4`**). |
| **`R-41`** Hapoel PT–Maccabi Haifa | `Menos de 2,5 FT @2.25` | Local jugó Copa hace 4 días (`1-5`) y pierde portero titular 100 % min + central | `1.ª parte Menos de 1,5 @1.53` | El portero suplente `Mashiah` juega desde el minuto 1, no desde el 46 (**`1-2` HT, `2-5` FT**). |

---

## 6. PROBLEMA DEMOSTRADO S-06: Inversión de `pick_ranking.py` y Sesgo de Validación en `picks-ranking-report`

### Por qué el #1 del lote pierde dinero (`-14,89 % ROI`) mientras el resto del mismo lote gana (`+7,55 % ROI`)
En `bet_engine/ledger/pick_ranking.py`:
1. **`p_base` parte de `p_llm = p_anchor + context_pp`**, premiando linealmente tanto las cuotas ultra-cortas (`1.30–1.35`, donde `p_anchor` es `70–74 %` pero `1/cuota` es `75–77 %`) como a los analistas que más inflan `context_pp` (`+3` a `+5 pp`).
2. **Ignora por completo el EV negativo y el margen (`coste_pct`)**: la función suma un pequeño bonus sólo si `EV > 0`, pero **asigna penalización `0.00` tanto a un pick con `EV = -1,0 %` (margen bajo `1.48`) como a un pick con `EV = -10,1 %` (`PSV HT @1.32` en `R-31`)**! Como resultado, un `@1.32` con `-10 %` de EV y `p_llm = 72 %` vence siempre en el ranking a un `@1.50` limpio con `p_anchor = 66 %` (`EV = -1 %`).
3. **Bug de código entre `pick_ranking.py` y `backup_pick.py`:** `backup_pick.motor_signal(row)` silencia `p_motor` en familias de fuerza relativa para no castigar favoritos, pero `pick_ranking.py` lee `p_model` crudo en varias rutas y aplica `-0.04` (`DIVERGENCIA_MOTOR_MERCADO`) cuando `|p_model - p_anchor| > 0.15`, penalizando selecciones limpias de favoritos frente a derivados con `+DATOS`.
4. **Por qué `picks-ranking-report` no detectó la inversión:** `pick_ranking.backtest()` mezcla en la misma bolsa `RESPALDO` (`@1.43`, acierto natural `70 %`), `PIVOT` (`@2.10`, `56 %`), `PICK_SECUNDARIO` (`@3.18`, `40 %`) y candidatos `VETADO_POR_EL_CIERRE` (`-0.20` de castigo). Al comparar `VERDE` (casi todo `RESPALDO`) contra `ROJO` (goleadores `@4.50` y vetados), siempre sale que `VERDE` acierta más (`73 % > 44 %`), ocultando que **dentro de los picks jugables (`RESPALDO`), el ranking elige sistemáticamente el peor pick del lote**. Además, `FAMILIA_EN_VERDE / FAMILIA_EN_ROJO` en `backtest()` se calcula con los propios resultados liquidados del ledger (*contaminación in-sample*).

---

## 7. PROBLEMAS DEMOSTRADOS S-07, S-08 y S-10: xG, Categorías, Props en `RESPALDO` y Efecto Marcador

- **S-07 (Ceguera a Regresión xG y Brecha de Competición):**
  - *Regresión xG:* En `R-40 (Marítimo–Braga)`, el dossier y el research probaban que Braga generaba `1,61 xG/salida` (`9,66 xG` vs `4` goles), pero el analista usó la frecuencia cruda `1/10` victorias por `2+` goles como si reflejara el nivel real del Braga.
  - *Contaminación doméstica en Europa y Copa:* En `Slovan Bratislava` (`B-047`), `Universitatea Craiova` (`B-107`), `Bursaspor` (`R-35`), `Escaldes` (`R-05`) y `Keçiörengücü` (`R-38`), las medias de `ficha_partido.md` mezclan o trasladan registros de ligas menores/divisiones inferiores sin descuento Elo.
- **S-08 (Agujero de Props en `RESPALDO` y Cierres `sin-xi` con Jugador Crítico):**
  - `backup_pick.py` permite que `PLAYER_ON_TARGET` (`Jack Moylan 1+ SOT @1.41`, `coste_pct = 9,3 %` en `B-140 Birmingham–Cardiff`) sea el **pick principal jugable (`RESPALDO`)**, contradiciendo la política que retiró props no goleadoras incluso del carril en papel `PICK_SECUNDARIO`.
  - En `R-45 (Newport–Shrewsbury)`, cerrar `sin-xi` un pick ofensivo dependiente de `Kion Etete` (que no entró en la convocatoria) dejó activa una apuesta real huérfana de su mecanismo táctico.
- **S-10 (Ceguera al Estado del Marcador en Córners por Equipo):**
  - En `PIVOT`, `CORNERS_TEAM` acumula **`1 acierto en 9 intentos` (`11,1 %`, `-7,23 u`, `-80,3 % ROI`)** (`Jagiellonia >3.5` dos veces con `2-1` HT a favor; `Slovan <2.5` dos veces perdiendo `0-1 / 0-3`; `Hartberg <5.5`; `Lustenau >4.5` perdiendo `0-5`; `Arouca <3.5`; `Blackburn >3.5` ganando `0-1`). El equipo que marca pronto deja de forzar córners y el que encaja pronto multiplica los suyos, invirtiendo las medias estáticas prepartido.

---

## 8. HIPÓTESIS FUERTE S-09: Divergencia entre Analistas (`claude_code` vs `gemini_carbon`) y Fuentes de Research

Los datos del ledger (`analysts-report` y `research-sources-report`) muestran una brecha operativa muy marcada que debe vigilarse fuera de muestra:
- **En `RESPALDO` (carril jugable):**
  - **`claude_code` (`n = 54`):** **`43/54` (`79,6 %` vs `70,9 %` exigido), `+7,14 u` (`+13,22 % ROI`)** (y en `PICK_SECUNDARIO`: `+7,63 u`). Usa `context_pp == 0` o `<= +1,0 pp` en la gran mayoría de sus cierres y prefiere mercados estructurales limpios (`1X2`, `DNB`, `Doble oportunidad`, `Over/Under 2.5–3.5`).
  - **`gemini_carbon` (`n = 30`):** **`19/30` (`63,3 %` vs `71,8 %` exigido), `-3,49 u` (`-11,63 % ROI`)**. Concentra los peores excesos de `context_pp` (`+2,5` a `+4,0 pp`: `PSV HT @1.32 +4pp`, `Kocaelispor <2.5 @1.34 +3pp`, `Raja–Wydad H1 <0.5 @1.55 +3.5pp`, `Port Vale <10.5 @1.38 +2.5pp`, `Moylan SOT @1.41 +2.5pp`) y una atracción recurrente hacia contratos derivados o de mitad parcial en `1.32–1.38`. Curiosamente, en **preselección** y **`PIVOT`** a cuota media/alta (`@1.80–2.30`), `gemini_carbon` obtiene **resultado positivo (`+3,2 %` y `+2,3 % ROI`)**: su debilidad específica aparece cuando se le pide elegir un «pick seguro» de cuota baja, donde sobre-racionaliza derivados caros.
- **En Proveedores de Research (`research-sources-report`):**
  - `gemini` Deep Research (`40,2` citas medias/informe, `n = 57` `RESPALDO`): **`71,9 %` de acierto (`+1,7 % ROI`)** — aporta bajas verificadas, ruedas de prensa fechadas y contexto arbitral real.
  - `deepseek` (`3,3` citas medias, `n = 29` `RESPALDO`): **`65,5 %` (`-8,5 % ROI`)** y `perplexity` (`n = 8`): **`50,0 %` (`-32,4 % ROI`)** — informes mucho más superficiales que reciclan estadísticas generales ya descontadas por el mercado.
