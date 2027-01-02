# 03. EVALUACIÓN *EX-ANTE* DEL MEJOR PICK POR LOTE, VICTORIAS CON SESGO Y DECISIONES `NO_BET`

**Objetivo (Secciones 1 y 4 de la Auditoría):** Evaluar **sin sesgo retrospectivo (*zero hindsight bias*)** si Bet Tactical Engine selecciona realmente las mejores oportunidades identificables con la información disponible antes del saque inicial, auditar con la misma severidad las **victorias obtenidas con mal razonamiento** (incluidos los 3 `PICK_LLM`), y revisar si los filtros y decisiones `NO_BET` están bien justificados o eliminan valor legítimo.

> [!IMPORTANT]
> ### FE DE ERRATAS METODOLÓGICA (2026-12-31)
> 1. **La tabla de la Sección 1 NO es una validación fuera de muestra real:** El «Ranking Propuesto (EV Conservador)» incorpora una penalización de `-0,04` a `cuota <= 1,35` elegida tras observar toda la muestra (incluido el periodo `>= 21-dic`). Sin ese castigo ad-hoc a `<= 1,35`, el resultado en `>= 21-dic` (`n = 11` lotes) cae de `+0,31 u` a **`-2,68 u`**.
> 2. **Potencia muestral del #1 de lote:** `23/37` frente a `~26` esperados al azar no demuestra estadísticamente que `pick_ranking.py` esté invertido; el seguimiento guardado en `batch_first_picks` (`4/8`) necesita ~30 lotes nuevos para extraer conclusiones.
> 3. **Props en `RESPALDO` (`Jack Moylan 1+ SOT @ 1.41`):** No fue un agujero accidental de código; `PLAYER_ON_TARGET` sigue permitido por decisión expresa del usuario, mientras `PLAYER_SHOTS`, `PLAYER_FOULS_COMMITTED` y `PLAYER_TACKLES` ya estaban bloqueados en `PAPER_ONLY_PROPS` desde el 29-dic.

---

## 1. ¿Estamos Seleccionando los Mejores Picks Disponibles en Cada Lote?

### Veredicto Cuantitativo y Cualitativo: **NO en el ordenamiento del lote (`#1`), SÍ con frecuencia a nivel de candidatos identificados pero relegados a `#2–#3` o `PIVOT`.**

La prueba más limpia y libre de sesgo retrospectivo consiste en comparar, dentro de los **37 lotes con 2 o más picks `RESPALDO` liquidados**, el pick que el motor coronó como **#1 del lote** frente a sus hermanos del mismo lote, y frente a un criterio estrictamente *ex-ante* de **Valor Esperado Conservador Neto de Margen** (`p_conservadora * cuota - 1`, sin auto-empuje `context_pp > 0`, sin `ANCHOR_MODEL` no acreditado y penalizando la franja de alto vig `<= 1.35`):

| Estrategia de Selección del #1 por Lote *(37 lotes multi-pick)* | Muestra Total (`n=37`) | Acierto Total (% vs req) | PnL / ROI Total | `TRAIN (< 21-dic, n=26)` | `FUERA DE MUESTRA (>= 21-dic, n=11)` |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **`pick_ranking.py` Actual (#1 del lote)** | 37 | **23/37 (`62,2 %` vs `72,5 %`)** | **`-5,51 u` (`-14,89 %`)** | `18/26` (`69,2 %`, **`-4,92 % ROI`**) | **`5/11` (`45,5 %`, `-38,45 % ROI`)** |
| **Resto del mismo lote (`#2..#4` descartados como #1)** | 74 | **55/74 (`74,3 %` vs `69,4 %`)** | **`+5,59 u` (`+7,55 %`)** | `41/54` (`75,9 %`, **`+10,37 % ROI`**) | `14/20` (`70,0 %`, `-0,05 % ROI`) |
| **Ranking Propuesto *Ex-Ante* (EV Conservador Neto de Margen)** | 37 | **31/37 (`83,8 %` vs `69,4 %`)** | **`+7,74 u` (`+20,92 %`)** | `23/26` (`88,5 %`, **`+28,58 % ROI`**) | **`8/11` (`72,7 %`, `+2,82 % ROI`)** |

*(En los 8 lotes recientes con `batch_first_picks` bloqueados formalmente en vivo en base de datos, el #1 actual firmó **`4/8` (`50,0 %`, `-2,27 u`)**, frente a `4,08` victorias esperadas por elección aleatoria uniforme dentro del lote).*

---

## 2. Casos Forenses *Ex-Ante* Donde el Lote Tenía una Opción Claramente Superior

A continuación se documentan los casos más reveladores donde, **únicamente con los números prepartido (`ancla`, `Pinnacle`, `coste_pct`, `XI confirmado` y hallazgos del research, sin mirar el marcador final)**, la decisión de selección o ranking fue subóptima:

### A. Nivel Lote (El `#1` elegido era inferior *ex-ante* a otro `RESPALDO` del mismo lote)

1. **Lote `B-102` (`8b44021f...`, `2026-12-20T19:00`, 4 `RESPALDO`):**
   - **Coronados arriba por `pick_ranking.py`:** `PSV 1.ª parte @ 1.32` (`ancla 68,1 %`, `EV justo = -10,1 %`, inflado artificialmente con **`+4,0 pp`**) y `Schalke marca en ambas partes: No @ 1.35` (`+2,0 pp`, derivado de alto vig). Ambos fueron apuestas reales y ambos perdieron (`R-31`, `R-30`).
   - **Alternativa superior *ex-ante* en el mismo lote:** `Santa Clara o X @ 1.44` (o en el lote contiguo) / `Estrela–Marítimo Más de 1,5 @ 1.32` / `Atalanta–Napoli`: a nivel puramente *ex-ante*, cualquier contrato con `EV >= -3 %` y `context_pp <= +1 pp` dominaba por más de **+7 pp de EV** al `-10,1 %` de `PSV HT @ 1.32`.
2. **Lote `B-117` (`e1894e38...`, `2026-12-24T12:00`, `batch_first_picks` bloqueado):**
   - **Coronado #1 (`score 0.7512`):** `Keçiörengücü–Kocaelispor -> Kocaelispor Menos de 2,5 @ 1.34` (`EV justo = -7,4 %`, inflado con **`+3,0 pp`**, en un cierre `sin-xi` donde el propio analista alertaba de un **virus y rotación local** en el equipo de 2.ª división; `R-38`).
   - **Mejor pick *ex-ante* del lote (#2 relegado):** `Al Nasr – Khorfakkan -> Más de 2,5 goles @ 1.44` (`ancla 64,1 %` vs `69,4 %` req, `EV -7,6 % -> -4,8 %` sin riesgo vírico en contra y con muestra consistente `8/10` bajo el técnico vigente). *Ex-ante*, entre dos picks de EV similar, jamás debía ganar el que tenía una alerta sanitaria contraria en Copa `sin-xi`.
3. **Lote `B-133` (`c7127705...`, `2026-12-28T18:00`, `batch_first_picks` bloqueado):**
   - **Coronado #1 (`score 0.7357`):** `Gil Vicente–Arouca -> 1.ª parte Menos de 1,5 @ 1.33` (`+2,0 pp` + `+DATOS` sesgado en `GOALS_H1`, contradiciendo el propio dato de que Arouca marcaba `6/11` goles entre el `0'` y el `30'`; `R-39`).
   - **Alternativa superior *ex-ante* en `FID 1575586 Marítimo–Braga` (no elegida):** En la tabla *ex-ante* de `Marítimo–Braga`, **`1X2 SC Braga @ 1.70`** tenía el **menor coste de margen de todo el lote (`coste_pct = 6,9 %` frente a `7,8 %–10,4 %` de los derivados)** y era el **único contrato alineado con el gran hallazgo del research** (`Braga 9,66 xG` en 6 salidas con Franclim Carvalho). El sesgo hacia cuotas cortas (`1.33–1.37`) hizo descartar `Braga @ 1.70` y elegir dos contratos contrarios a los propios hallazgos (`Gil Vicente H1 <1.5 @1.33` y `Marítimo +2 @1.37`).
4. **Lote `B-139` (`db18c554...`, `2026-12-29T18:00`, `batch_first_picks` bloqueado):**
   - **Coronado #1 (`score 0.7641`):** `Wrexham–Blackburn -> Más de 1,5 goles @ 1.35` (`coste 7,4 %`, inflado por `+DATOS` en `GOALS_FT`; `R-43`), acompañado en el lote por `Hapoel PT–Maccabi Haifa H1 <1.5 @ 1.53` (`coste 8,6 %`, pese a la baja del portero titular local!).
   - **Mejor oportunidad *ex-ante* identificada en el propio lote (relegada a `PIVOT`):** En `Hapoel PT–Maccabi Haifa`, **`Maccabi Haifa -1 (1X2) @ 2.00`** (`ancla 46,0 %`, `EV -8 %` base pero con un **catalizador real y verificable de información previa**: HPT venía de perder `1-5` hacía 4 días y jugaba sin su portero titular del 100 % de minutos `Omer Katz` ni su central `Israelov`) o `Maccabi Haifa 1X2` simple (`~1.42–1.45`), que capitalizaba directamente la baja del portero en lugar de ponerse delante de ella con un `Under` de 1.ª parte.
5. **Lote `B-140` (`0835dd28...`, `2026-12-29T20:00`, `batch_first_picks` bloqueado):**
   - **Coronado #1 (`score 0.7218`):** `Port Vale–Bristol Rovers -> Menos de 10,5 córners @ 1.38` (inflado con **`+2,5 pp` duplicados** sobre `ANCHOR_MODEL`, `R-44`), mientras en `Birmingham–Cardiff` se colaba una prop `Jack Moylan 1+ SOT @ 1.41` (`coste 9,3 %`, `+2,5 pp`) y en `Newport–Shrewsbury` un derivado `@1.47` (`coste ~9 %`, `EV -8,9 %`) sin XI de `Kion Etete` (`R-45`).
   - **Mejor pick *ex-ante* indiscutible del lote:** **`FID 1557546 Tottenham – Brighton -> Menos de 3,5 goles @ 1.44`**, que tenía el **menor coste comercial de todo el lote (`coste_pct = 6,7 %` vs `8,9 %–9,3 %`)**, la liga más líquida y eficiente (Premier League), tesis de fatiga simétrica (`76,5 h`) y `context_pp = +0,5 pp` sin inflación artificial. Nuestro ranking propuesto *ex-ante* habría seleccionado **`Tottenham–Brighton Menos de 3,5 @ 1.44`** como #1 del lote.

### B. Nivel Partido (El `PIVOT` en papel era *ex-ante* superior al `RESPALDO` jugado)

En al menos **7 encuentros**, la comparación estrictamente prepartido muestra que el analista relegó a `PIVOT` la expresión limpia de su tesis porque tenía cuota `1.55–2.00`, y forzó como `RESPALDO` un contrato corto `1.30–1.53` de peor calidad:
1. **`FID 1565334 U. Cluj – CFR Cluj` (`B-060`):** Tesis = superioridad clara de U. Cluj ante CFR en crisis (`PIVOT: U. Cluj 1X2 @ 1.62`, ancla `57,9 %`, EV `-6,2 %`). `RESPALDO` elegido = `CFR +1 en 1.ª parte @ 1.65` (ancla `53,0 %`, **EV `-12,5 %`** y contrario a su propia tesis!).
2. **`FID 1584494 Çorum – Amed` (`B-060`):** Tesis = crisis ofensiva de Çorum (4 derrotas seguidas, `-47 %` goles). `PIVOT: Amed +0.5 (X2) @ 1.52` (dominaba a Doble Oportunidad `1.48` y estaba respaldado por Pinnacle `61,6 %`, EV `-6,4 %` -> menor vulnerabilidad a hundimiento local) frente a `Under 3.5 @ 1.38`.
3. **`FID 1550234 Napoli – AC Milan` (`B-072`):** XI confirmado del Milan con 4 centrales ante Allegri. `PIVOT: X o AC Milan @ 1.65` (`ancla 57,0 %`, EV `-6,0 %`, alineado con el XI defensivo) dominaba *ex-ante* a `1.ª parte Más de 0,5 @ 1.30` (`ancla 70,8 %`, **EV `-8,0 %`** y contrario al XI de 4 centrales).
4. **`FID 1638207 Bologna – Palermo` (`B-078`):** `PIVOT: Menos de 3,5 goles @ 1.41` tenía **respaldo explícito de Pinnacle (`66,0 %`, EV `-6,9 %` -> `-5,0 %` con XI sin los dos goleadores del Palermo)**, mientras `Bologna 1X2 @ 1.52` se compraba tras caída post-XI en eliminatoria copera.
5. **`FID 1556737 Dundee Utd – Kilmarnock` (`B-097`):** Nuevo entrenador defensivo en Kilmarnock (`5-3-2`). `PIVOT: Dundee Utd más córners @ 1.63` era coherente con asedio contra bloque bajo, mientras `Gol en ambas partes: Sí @ 1.42` ignoraba ese mismo bloque bajo.
6. **`FID 1555586 Hapoel PT – Maccabi Haifa` (`B-139`):** Baja del portero titular 100 % min + central local. `Maccabi Haifa 1X2 / -1 @ 2.00` atacaba la baja; `1.ª parte Menos de 1,5 @ 1.53` se ponía delante de ella.
7. **`FID 1563942 Port Vale – Bristol Rovers` (`B-140`):** 4 delanteros de Port Vale lesionados + sequía visitante. `PIVOT: Menos de 2,5 goles @ 1.73` (`coste 7,7 %`) atacaba directamente la falta de gol con mucho menor margen que `Menos de 10,5 córners @ 1.38` (`coste ~10 %`).

---

## 3. Auditoría de Victorias con Razonamiento Defectuoso («Falsos Positivos»)

Una regla cardinal de esta auditoría es **no confundir una victoria con una buena decisión**. Entre los 91 `RESPALDO` ganadores y los 3 `PICK_LLM` ganadores, identificamos **tres familias claras de victorias afortunadas con defectos *ex-ante* severos**:

### A. Los 3 `PICK_LLM` Ganadores (`3/3`, `+3,73 u`) — Por Qué Fue Correcto Congelar el Carril el 29-dic
Aunque `PICK_LLM` luce un `100 %` (`3/3`), la auditoría *ex-ante* demuestra que **2 de los 3 ganadores nacieron directamente de una fuga matemática no acreditada**:
1. **`FID 1557507 Arsenal – Bournemouth` (`B-070`, `BTTS: Sí @ 1.83`, ganado `4-1`):** Usó `ancla = 55,09 %` **`MODELO`** (el modelo aditivo que infla `+10,1 pp` el `BTTS Sí` cuando hay un favorito local fuerte!) y además el analista le sumó **`+4,0 pp`** de contexto público ( el mismo partido donde en `RESPALDO` sumó `+5,0 pp` a `Bournemouth +1.5 @ 1.45` y perdió `4-1` en `R-14`). Sin el ancla `MODELO` sesgada en `BTTS`, este `PICK_LLM` jamás habría superado el umbral de `+3 %` EV.
2. **`FID 1575567 FC Porto – Estrela` (`B-072`, `BTTS: Sí @ 2.30`, ganado `3-2`):** Exactamente el mismo defecto: partido de favorito local pesadísimo (`FC Porto` en Do Dragão contra `Estrela`), donde el mercado daba `~39–40 %` a `BTTS Sí`, pero el motor aditivo (`p_motor = 56,01 %`, calibrado `ancla MODELO = 47,90 %`) regaló **+8 pp ficticios** al gol visitante, a los que se sumaron `+2,0 pp` para alcanzar `49,9 %` (`EV +14,8 %` ilusorio). Que Estrela marcara dos goles fue fortuna dentro de un sesgo que a largo plazo pierde dinero (`R-09 Málaga–Barça 0-6`, `R-15 Hearts–Motherwell 3-0`).
3. **`FID 1600395 Kaizer Chiefs – TS Galaxy` (`B-076`, `¿Habrá gol en la 1.ª parte?: No @ 2.60`, ganado `0-0` HT / `1-1` FT):** Aquí la lectura táctica de la liga sudafricana sí tenía fundamento real (dos bloques de arranque lentísimo en PSL), pero el ancla `37,59 %` incluía **`+DATOS`** de un motor de mitades (`42,74 %`) hoy ya reconocido como sesgado (retirado el 30-dic) más **`+3,5 pp`** de contexto.

> **Diagnóstico sobre `PICK_LLM`:** Congelar el carril de valor el 29-dic a pesar de ir `3/3` (`+3,73 u`) fue una **decisión de gestión excelente**: evitó que el sesgo de `BTTS ANCHOR_MODEL` produjera una regresión dolorosa en cuanto aumentara la muestra.

### B. Victorias `RESPALDO` con Defectos Estructurales Graves *Ex-Ante*
1. **`FID 1563359 Birmingham – Cardiff` (`B-140`, `29-dic`, `Jugador 1+ tiro a portería -> Jack Moylan @ 1.41`, ganado en `3-4`):** **Falso positivo crítico.** Se coló una **prop individual no goleadora** como pick principal jugable con **`coste_pct = 9,3 %`** y **`+2,5 pp`** de contexto, en un partido donde el propio cierre tenía `Birmingham Más de 1,5 goles @ 1.52` (`PIVOT`, mucho más limpio y menos expuesto a una lesión en el minuto 10 de Moylan).
2. **Cuotas ultra-cortas `< 1.30` antes del piso del 18-dic (y `1.30–1.33` posteriores con alto vig e inflación de `+pp`):**
   - `FID 1654373 Sant Andreu – Valencia` (`2.ª parte Más de 0,5 @ 1.23`, `B-083`): riesgo/recompensa asimétrico extremo (exige `81,3 %` para empatar).
   - `FID 1648198 PSV – Vitesse` (`PSV Más de 2,5 goles @ 1.26`, `B-083`): iba `0-0` al descanso y se salvó con 3 goles en la 2.ª mitad pagando `1.26`.
   - `FID 1550227 Atalanta – Genoa` (`1.ª parte Más de 0,5 @ 1.29`, `B-074`): auto-inflado con **`+4,0 pp`** por rachas `5/5` de `ficha_partido.md` y `+DATOS` en `GOALS_H1`.
   - `FID 1603645 Krasava Ypsonas – Omonia Aradippou` (`1.ª parte Más de 0,5 @ 1.38`, `B-105`): auto-inflado con **`+4,0 pp`** por una racha `10/10` de `ficha_partido.md` más `+DATOS` en `GOALS_H1` (salvado por un único gol `1-0`).
3. **Victorias apoyadas en las mismas fugas de familias que causaron derrotas:**
   - `FID 1575254 1. FC Köln – RB Leipzig` (`BTTS Sí @ 1.37`, `ANCHOR_MODEL` en `@1.37`), `FID 1552267 Fortuna Sittard – Sparta` (`BTTS Sí @ 1.57`, `ANCHOR_MODEL`), `FID 1558706 Zulte Waregem – Standard` (`Tiros a puerta > 7,5 @ 1.36`, `ANCHOR_MODEL` en `ON_TARGET_COLLECTIVE` + `+3,0 pp`), `FID 1600394 Durban City – Marumo` (`Portería a cero: No @ 1.63`, fuga `CLEAN_SHEET +DATOS`), `FID 1603107 Al-Ahli – Al-Ettifaq` (`Multigol equipo 1-4 @ 1.50`, fuga `MULTIGOAL_TEAM +DATOS`).

---

## 4. Evaluación de Decisiones `NO_BET` y Filtros de Preselección / Descarte

### A. Decisiones `NO_BET` sobre Candidatos de Preselección: **Alta Calidad Analítica (El Mayor Activo Actual del Motor)**
De los **301 encuentros**, **172** llegaron a cierre LLM (`196` filas en `llm_decisions`), y en **37 encuentros cerrados** el partido quedó en `NO_BET` puro sin ningún pick jugable (`0 RESPALDO / 0 PICK_LLM`), mientras que en otros `~130` encuentros el cierre **vetó correctamente el candidato de preselección** antes de bajar a `RESPALDO`.
- **Verificación empírica de la calidad del veto:** Cuando el cierre descartó/degradó candidatos de preselección (`context_pp < 0`), el Brier mejoró de `0.2431` a `0.2372`, y evitó pérdidas claras documentadas en la tabla integral (`04_ANEXO_INTEGRAL...`), tales como:
  - *Vetos por Pinnacle en contra:* `Dortmund–Inter (BVB 1X2 @2.80, Pinnacle -8,2 %; acabó 2-1 tras ir 0-1, Stuttgart–Lille 1X2 @2.00 Pinnacle -8,5 % -> acabó 0-1!)`, `Arsenal–Real Madrid (Arsenal 1X2 @2.30, Pinnacle -2,9 % -> acabó 2-4!)`, `Hapoel BS–Juventus (Menos de 3,5 @1.82, Pinnacle -9,8 % -> acabó 1-5!)`, `PSG–Paris FC (Menos de 3,5 @1.65, Pinnacle -8,1 %)`, `Chesterfield–Oldham (Más de 3,5 @2.70, Pinnacle -10,3 % -> acabó 0-1!)`.
  - *Vetos por XI oficial / bajas / cambio táctico:* `Bournemouth–Brighton` (`Ayari` y `Tavernier` suplentes -> `0-0`), `Napoli–Club Brugge` (`Napoli <1.5 goles` vetado al salir con tridente ofensivo 4-3-3 -> Napoli marcó 2), `Cruz Azul–Chivas` (`Cruz Azul >4.5 SOT` vetado al ver el `5-3-2` con Lira de central), `Granada–Athletic` (`Granada 1X @2.65` vetado al ver la rotación defensiva de Pacheta y ataque titular del Athletic -> **`0-6`!**), `Atalanta–Napoli` (`Más de 3,5 tarjetas` vetado por árbitro permisivo Mariani `3,31` amarillas/p), `Real Betis–Racing` (`Más de 4,5 tarjetas` vetado por árbitro permisivo Ortiz Arias).
  - *Vetos por incentivos de torneo / altitud / ruptura de entrenador:* `Universitario–Sport Huancayo` (altitud + penaltis directos + bajas), `River Plate–Independiente` (`River <1.5 goles` vetado por asimetría eliminatoria -> **`6-1`!**), `Sturm Graz–Austria Vienna` (`BTTS Sí` vetado por destitución de entrenador -> **`1-0`!**).

> **Conclusión sobre los vetos:** El módulo de contraste cualitativo (`research` + `XI` + `árbitro` + `Pinnacle`) **funciona extraordinariamente bien cuando actúa como filtro negativo**. El problema del sistema NO es cómo veta, sino qué hace *después* de vetar cuando se siente obligado a emitir igualmente un `RESPALDO` en casi todos los partidos.

### B. Fricciones Técnicas que Sí Eliminaron Oportunidades Válidas
1. **Cortes operativos `SIN_NUMEROS_MOTOR` / `MODEL_LEAD_BELOW_30` y `INVALIDO_FORMATO` tempranos:** En partidos como `Sunderland–Crystal Palace` (`B-100`), `Polokwane–Golden Arrows` (`B-082`), `OH Leuven–Westerlo` (`B-124`), `Parma–Fiorentina` (`B-071`) o `Venezia–Monza` (`B-100`), el refresh entró con `< 30` minutos o sin regenerar `numeros_motor.json` tras descartar una prop, forzando `NO_BET` técnico sin evaluar mercados colectivos (el parche del **30-dic** que preserva los números colectivos en refresh de prop resuelve gran parte de esta pérdida de cobertura!).
2. **Preselección desconectada del carril jugable antes del 30-dic:** Durante todo diciembre, la preselección buscaba candidatos de cuota alta (`@1.80–3.20`) para `PICK_LLM` (vetados en el ~98 % de los casos), obligando al cierre a improvisar desde cero un `RESPALDO` en `1.30–1.60` en los últimos párrafos del análisis. El parche del **30-dic** en `prematch_hour_batch.py` (`_main_pick_preselection_lines` cuando `valor = CONGELADO`) alinea por fin la preselección con el pick principal, **pero debe acompañarse de los filtros P0 de margen y exclusión de derivados `<= 1.35`**, o de lo contrario preseleccionará desde el inicio esas mismas trampas de alto vig.
3. **Obligación implícita de sacar `RESPALDO` en partidos sin opción limpia:** En encuentros como `R-35 (Başakşehir–Bursaspor)`, `R-36 (Kifisia–Kalamata)`, `R-38 (Keçiörengücü–Kocaelispor)` o `R-45 (Newport–Shrewsbury)`, tras vetar el candidato principal **no existía ningún contrato en `1.36–1.65` con `coste_pct` razonable y tesis limpia**. Forzar un `RESPALDO` convirtió buenos `NO_BET` en apuestas reales perdedoras. **`NO_BET` total del encuentro (sin `RESPALDO`) debe ser el resultado estándar siempre que ningún candidato supere el suelo de `EV_conservador`.**
