# Auditoría: el motor de resultado comprime al favorito (2026-12-14)

Origen: auditoría de los 4 cierres del lote 2026-12-14 17:00 (paquete `8848bf9aee3b44b4a2d43ebf3c0f364d`,
refresh `2026-12-14_16-00-36_auto`). Dinamo (Lokomotiva–Dinamo) salía con motor 47,4 % frente a 71,5 % del
mercado sin margen, Beşiktaş con 44,6 % frente a 60,6 % y Atalanta con 46,8 % frente a 53,1 %. El pick de
respaldo rechazó el 1X2 de Dinamo por `RESPALDO_CONTRA_MOTOR`, y la tabla de candidatos ordenó primero los
hándicaps positivos del débil y los «Menos» del favorito: respaldos Lokomotiva +3 (motor 88 %) y
Beşiktaş Menos de 2,5 (motor 78 %).

Datos: `outputs/ledger/ledger.sqlite`, tabla `observations` (todas las opciones de cada lote, con
`p_model_raw` y el precio sin margen; precio sin margen 1X2 recalculado con devig proporcional a partir de
`odd_last`). Scripts de solo lectura; no se ha tocado ninguna calibración.

## 1. 1X2: sesgo motor − mercado del favorito

314 partidos con las tres patas y motor (303 liquidados). Favorito = pata local o visitante con menor cuota.

| Cuota del favorito | n | Sesgo (mediana) | Ganó el favorito | Precio sin margen | Motor | Brier precio | Brier motor |
|---|---|---|---|---|---|---|---|
| < 1,30 | 34 | **−25,1 pp** | 87,9 % | 77,4 % | 50,6 % | 0,115 | 0,249 |
| 1,30–1,50 | 45 | **−17,7 pp** | 69,0 % | 65,6 % | 47,3 % | 0,213 | 0,273 |
| 1,50–1,80 | 82 | **−13,9 pp** | 70,0 % | 57,0 % | 43,8 % | 0,223 | 0,284 |
| 1,80–2,20 | 83 | −4,4 pp | 44,9 % | 46,8 % | 42,3 % | 0,247 | 0,246 |
| ≥ 2,20 | 70 | −0,8 pp | 25,7 % | 39,0 % | 38,4 % | 0,211 | 0,217 |
| **Total** | 314 | **−9,8 pp** | 55,1 % | 53,6 % | 43,4 % | 0,213 | 0,253 |

- **Es sistemático y crece con la fuerza del favorito.** El motor reparte la diferencia hacia el débil
  (+8,9 pp de mediana) y deja el empate casi igual (+0,3 pp; empate real 23,8 %, precio 23,6 %, motor 24,8 %).
- **No es un sesgo de sede:** favorito local −10,0 pp (n = 206), favorito visitante −9,6 pp (n = 108). Con
  favorito < 1,50: local −20,7, visitante −23,1.
- **Cuando diverge, acierta el mercado (y se queda corto él también).** Con sesgo < −15 pp (n = 95) el
  favorito ganó el 75,8 %: precio 67,0 %, motor 43,9 %. El mercado ya infravalora un poco al favorito; el
  motor lo infravalora mucho más.
- **Causa probable:** el motor de resultado sale de medias de API-Football por equipo que no ajustan por la
  fuerza del rival (ya documentado en `engine_numbers.RESULT_FAMILIES`): las medias regresan a la del
  partido tipo y el favorito queda comprimido hacia el 50 %.

## 2. Campo compartido (local en el estadio del rival)

Con el `venue` de `fixtures` (solo 2.424 de 4.911 partidos lo traen y el "estadio habitual" sale ruidoso)
solo se identifica con seguridad **un** caso de local en el estadio del rival: Lokomotiva–Dinamo (Maksimir),
aún sin liquidar. Los otros 4 "coincidencias" son ruido del dato (FC Zürich–Lugano, etc.). **El campo
compartido no explica el sesgo**: los 312 partidos sin campo compartido tienen el mismo −10 pp. Como mucho
suma unos puntos en ese partido concreto (el motor da a Lokomotiva una ventaja de local que en Maksimir no
existe): la diferencia local/visitante del sesgo es ~2 pp. Es contexto que aporta el analista, no un
arreglo del motor.

## 3. Derivadas: hándicaps, doble oportunidad, DNB y por equipo

Selecciones que favorecen al favorito (pro-FAV) o al débil (pro-DOG) del 1X2, precio sin margen de su
propio mercado (`p_market_fair_open`).

| Familia | Lado (fav < 1,60) | n | Sesgo | Acierto | Precio | Motor | Brier precio / motor |
|---|---|---|---|---|---|---|---|
| Hándicap europeo | pro-DOG | 216 | +19,7 pp | 39,6 % | 42,6 % | 63,3 % | 0,174 / 0,243 |
| Hándicap 1-2 | pro-DOG | 168 | +18,6 pp | 45,9 % | 50,7 % | 72,1 % | 0,215 / 0,295 |
| Doble oportunidad | pro-DOG | 108 | +17,6 pp | 23,3 % | 34,5 % | 53,4 % | 0,195 / 0,278 |
| DNB | pro-DOG | 31 | +17,2 pp | 12,0 % | 19,0 % | 36,9 % | 0,127 / 0,167 |
| Goles por equipo | pro-DOG | 527 | +12,0 pp | 41,9 % | 45,5 % | 58,5 % | 0,175 / 0,208 |
| Córners por equipo | pro-DOG | 453 | +8,5 pp | 43,5 % | 50,2 % | 59,7 % | 0,213 / 0,236 |
| Hándicap de córners 1X2 | pro-DOG | 149 | +12,3 pp | 32,9 % | 48,1 % | 62,3 % | 0,220 / 0,280 |
| Más córners | pro-DOG | 53 | +6,8 pp | 8,3 % | 22,6 % | 31,8 % | 0,096 / 0,142 |
| Goles por equipo 1.ª parte | pro-DOG | 302 | +8,4 pp | 47,3 % | 47,8 % | 56,7 % | 0,171 / 0,177 |

Con favorito ≥ 1,60 el sesgo es de 2–7 pp, mismo signo, y el motor sigue sin mejorar al precio.

**¿Hay un umbral por debajo del cual el motor sirve?** Brier del motor frente al precio por |motor − precio|
(todas las patas liquidadas) y acierto cuando el motor ve la selección **por encima** del mercado (lo que
premiaba la tabla del respaldo):

| Grupo | |gap| | n | Brier motor − precio | Motor > mercado: acierto / precio / motor |
|---|---|---|---|---|
| Resultado (1X2, DC, DNB, hándicaps) | < 5 pp | 2.329 | +0,0004 | 41,8 % / 41,5 % / 43,7 % |
| | 5–10 | 1.259 | +0,0109 | 36,1 % / 39,0 % / 46,2 % |
| | 10–15 | 886 | +0,0189 | 37,8 % / 40,0 % / 52,3 % |
| | ≥ 15 | 953 | +0,0757 | 36,6 % / 39,3 % / 61,9 % |
| Por equipo (goles, córners, más córners, hándicap córners) | < 5 | 3.746 | +0,0010 | 49,4 % / 50,2 % / 52,6 % |
| | 5–10 | 2.572 | +0,0081 | 53,1 % / 54,5 % / 61,8 % |
| | 10–15 | 1.373 | +0,0243 | 48,8 % / 52,3 % / 64,5 % |
| | ≥ 15 | 1.096 | +0,0578 | 45,7 % / 47,8 % / 68,8 % |
| Control: totales (goles, córners, BTTS) | < 5 | 3.888 | +0,0007 | 55,4 % / 55,5 % / 57,8 % |
| | 5–10 | 1.514 | **−0,0010** | **55,5 % / 51,4 %** / 58,3 % |
| | 10–15 | 315 | +0,0119 | 53,2 % / 51,4 % / 63,4 % |

Lectura: en las familias que reparten la fuerza entre los dos equipos, **«motor por encima del ancla» es una
antiseñal a partir de 5 pp** (acierta menos que el propio precio). Por debajo de 5 pp empata con el precio.
En los totales no pasa: de 5 a 10 pp el motor añade algo. Por eso el cambio se limita a las familias de
fuerza relativa y no toca totales.

## 4. Efecto en el pick de respaldo (ledger, último respaldo por partido)

De 49 respaldos, 19 son de familias con lado: **13 a favor del débil y 6 del favorito**. Liquidados:
pro-débil 5/9 (exigían 66,6 %; −1,78 u), pro-favorito 4/5 (exigían 68,9 %; +1,02 u). Muestra corta, pero
va en la dirección que predice el sesgo: la tabla empujaba al débil.

## 5. Cambio aplicado (`bet_engine/context/backup_pick.py`)

- `STRENGTH_FAMILIES` = `engine_numbers.RESULT_FAMILIES` + `TEAM_SPLIT_FAMILIES` (goles y córners por equipo,
  «más córners», hándicap de córners 1X2, «marca»).
- `motor_signal(row)`: la p del motor **no cuenta** si la fila trae `aviso_motor` (como antes) o si la familia
  es de fuerza relativa y |p_motor − precio sin margen| > `STRENGTH_MOTOR_MAX_GAP` = 5 pp (sin partición,
  contra el ancla). Devuelve el aviso `P_MOTOR_NO_FIABLE_FUERZA_RELATIVA`.
- `rejection_reasons`: `RESPALDO_CONTRA_MOTOR` usa `motor_signal`. Como el umbral (5 pp) es menor que
  `MAX_MOTOR_GAP` (10 pp), **en esas familias el motor ya no puede vetar un respaldo**; en totales sigue igual.
- `board()`: la fila silenciada lleva `aviso_motor`, ordena como neutra (0 pp: detrás de las que el motor
  fiable respalda, delante de las que el motor contradice) y la tabla dice «motor sin p fiable (comprime al
  favorito)».

Con el lote de hoy: el 1X2 de Dinamo vuelve a ser candidato válido; Lokomotiva +3 y Dinamo Menos de 2,5
pierden el primer puesto (sus +26 / +14 pp de motor ya no cuentan); en Gaziantep–Beşiktaş el 1X2 de
Beşiktaş queda primero por Pinnacle (65 %, +4,1 pp sobre el ancla).

Tests: `test/test_backup_pick.py` (`StrengthMotorTest`, 4 casos; el caso «motor contradice» del fixture pasa
de `HT_OR_FT` a `BTTS`, que no es de fuerza relativa). `python -m unittest discover -s test -p
test_backup_pick.py` → 13 OK.

No cambia: el ancla, el registro de `p_model` del respaldo en el ledger (sigue guardando la p cruda del
motor para medir), las calibraciones, `distributions.py` ni el backtest.

## 6. Seguimientos que quedan fuera

1. **Hecho (decisión del usuario, 2026-12-14): sin empuje `+DATOS` en las familias por equipo.**
   `engine_numbers.TEAM_SPLIT_FAMILIES` (la misma lista que usa `backup_pick`) entra en
   `NO_DATA_PUSH_FAMILIES` junto a `RESULT_FAMILIES`: su ancla es el precio sin margen. En el ledger el
   empuje empeoraba el Brier de esas familias (precio 0,1804 → ancla +DATOS 0,1817; en totales neutro).
   Efecto: el ancla de «Dinamo Menos de 2,5» baja del 59 % (+DATOS) al precio, y un PICK_LLM o respaldo en
   esas familias necesita más contexto propio. `RESULT_FAMILIES` no cambia (lo usa la política de stake).
   Tests: `test_pick_llm.py` (2 aserciones de GOALS_TEAM pasan a precio) y `test_backup_pick.py`.
2. **Encargo de cierre**: `candidate_summary_lines` muestra la p del motor de resultado sin aviso; marcar
   `aviso_motor` también allí (en `engine_numbers.build`) haría que el analista no lea «motor 47 %» como señal.
3. **Tarjetas por equipo / «más tarjetas»**: no medido (pocos datos); quedan fuera de `TEAM_SPLIT_FAMILIES`.
4. **Sin regenerar** `numeros_motor.json`: el cambio vive en `backup_pick`, así que aplica también a los
   archivos ya escritos al validar con `check-cierre-decision`.
