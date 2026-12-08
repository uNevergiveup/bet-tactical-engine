# P8 · Mercados "raros" de Bwin: clasificar, modelar, liquidar y medir

Estado: **fases 1, 2 y 3 hechas** (2026-12-06; ver runbook, "Mercados derivados de goles"). Sigue a P7 (liquidación de córners, tarjetas
y mitades).

## 1. Situación de partida

El scraper ya captura todos los mercados de la pestaña "Todo" (Tottenham–Arsenal: 142 mercados,
1.552 cuotas). El problema está después: `bwin_catalog._classify_selection` no reconoce muchos
encabezados y los guarda como `UNMAPPED_COMMERCIAL_MARKET`, sin familia, clave canónica, p del
modelo, ancla ni liquidación. En el ledger:

| Grupo | Filas | Tipos de encabezado* | Ejemplos |
|---|---:|---:|---|
| A · Derivados de goles | 7.139 | 414 | Parte con más goles, Goles totales exactos, Margen de victoria, Gana ambas partes, X marca en ambas partes, Doble oportunidad y goles/ambos marcan, Multigol, X gana sin recibir goles, Gana por exactamente 1/2 goles, Total de goles par/impar, 1ª parte resultado y total |
| B · Por minutos y desarrollo | 1.931 | 271 | Total de goles entre 00:00 y 15:00, Resultado al min. 30/60/75, X va por delante en algún momento, Empieza perdiendo y gana, Desarrollo del partido |
| C · Córners por mitad y rangos | 1.240 | 133 | Parte con más córners, X - Parte con más córners, 1ª parte - 1.º córner, Número de córners (0-15 o más), córners 1ª/2ª parte |
| E · Jugador | 5.262 | 76 | Total de entradas (N+), Jugador que marca y su equipo gana |
| Otros | 488 | 84 | Paradas del portero, cuotas mejoradas, Crea tu apuesta |

\* Muchos tipos son el mismo mercado con el nombre del equipo dentro ("Sevilla marca", "Elche
marca"). Al normalizar a `{LOCAL}` / `{VISITANTE}` quedan unas pocas decenas de patrones.

Que un mercado sea "raro" no lo hace impredecible. Lo que decide si se puede trabajar es si hay
datos para **modelarlo** (probabilidad) y para **liquidarlo** (resultado):

- **A**: todo sale del modelo de goles que ya existe (grilla FT y grilla de 1.ª parte con
  Dixon-Coles) y se liquida con el marcador final y el del descanso (P7 ya los guarda).
- **B**: se liquida con los minutos de gol (la caché de API-Football trae los eventos con
  minuto); se modela con el reparto de goles por tramos de cada equipo, que la ficha ya calcula
  (`match_dossier.PERIODS`).
- **C**: hoy no hay datos de córners por mitad, ni para modelar ni para liquidar. Es el cuello
  de botella del ejemplo "Parte con más córners".
- **E**: son props; siguen el régimen exploratorio de props (`PROPS_EXPLORATORY_ONLY`). Fuera de P8.

## 2. Reglas que no cambian

- Ningún mercado nuevo tiene stake del motor hasta batir a Bwin con IC 95 % > 0
  (`market_benchmark`, P5). Entran como exploratorios, con ancla, y pueden salir como
  PICK_LLM, AJUSTE_LLM o pivote en papel, que se miden.
- Mercados de muchas vías (goles exactos, margen de victoria, marcador múltiple) llevan mucho
  margen: el ancla es el precio menos el margen real del propio mercado (no el de dos vías) y se
  marcan `ALTO_MARGEN`, como ya se hace con el marcador exacto.
- Nunca se liquida con una clave que no se reconoce exactamente: lo dudoso queda NOT_SUPPORTED.

## 3. Fases

### Fase 1 · Derivados de goles (grupo A) — HECHA 2026-12-06

Implementada con 25 familias en `bet_engine/markets/goal_derived.py` (los nombres finales difieren
algo de la lista de abajo, p. ej. `GOALS_BOTH_HALVES` agrupa gol/equipo/ambos/2+ en ambas partes).
Tests: `test/test_goal_derived.py`.

1. **Clasificación** (`bwin_catalog.py`): normalizar el nombre del equipo a `{LOCAL}`/`{VISITANTE}` con
   los nombres del evento y mapear una tabla de patrones a familias nuevas con clave canónica:
   - `HALF_MOST_GOALS` (Parte con más goles: 1ª / 2ª / igual)
   - `EXACT_TOTAL_GOALS` (Goles totales exactos FT y 1ª parte; Total de goles 0-4+/0-5+/0-6+)
   - `WINNING_MARGIN` (Margen de victoria, Gana exactamente por 1/2)
   - `WIN_BOTH_HALVES`, `WIN_EITHER_HALF`, `TEAM_SCORES_BOTH_HALVES`, `GOAL_BOTH_HALVES`,
     `BTTS_BOTH_HALVES`, `TWO_PLUS_BOTH_HALVES`
   - `WIN_TO_NIL`, `TEAM_TO_SCORE` (X marca / X no cuenta)
   - `DOUBLE_CHANCE_AND_GOALS`, `DOUBLE_CHANCE_AND_BTTS`, `RESULT_AND_BTTS`, `WIN_AND_BTTS`
   - `MULTIGOAL` (partido, equipo, mitades) y combinaciones con resultado/doble oportunidad
   - `GOALS_ODD_EVEN`, `HT_LEAD_NOT_WIN` (Gana al descanso pero no el partido)
2. **Modelo** (`bwin_evaluator.py`): predicados sobre las grillas que ya existen. Lo que combina
   mitades usa una grilla de 2.ª parte con λ₂ = λ_FT − λ_H1 por equipo y mitades independientes
   (supuesto declarado en el contrato). Misma banda de incertidumbre y n efectivo que GOALS_FT.
3. **Liquidación** (`stats_settlement.py`): con `hg/ag` y `ht`; la 2.ª parte es final − descanso.
4. **Medida**: `update_market_benchmark.py --all-families`. Para mercados de tres o más vías se
   añade un Brier multiclase frente al precio sin margen del propio mercado.
5. **Tests**: un caso por familia (clasificación, predicado y liquidación) y la reliquidación del
   histórico `UNMAPPED_COMMERCIAL_MARKET` reclasificado.

Las observaciones antiguas se reclasifican desde su literal (encabezado + selección), sin volver
a hacer scraping, y se liquidan con P7.

### Fase 2 · Minutos y desarrollo (grupo B) — HECHA 2026-12-06

Implementada en `bet_engine/markets/minute_derived.py` (7 familias `md_*`). Diferencias con lo
previsto: el reparto por tramos es el medio de la caché (no por equipo con encogimiento: queda para
cuando haya medida); el orden de goles se calcula exacto en vez de simulado; `LEADS_AT_ANY_TIME`
no aparece en el histórico de Bwin y no se implementó. Tests: `test/test_minute_derived.py`.

1. **Datos**: añadir al `match_summary` de P7 la línea de goles con minuto (eventos `Goal`, sin
   tanda de penaltis, prórroga fuera) desde la caché, sin llamadas nuevas.
2. **Familias**: `GOALS_WINDOW` (goles entre min. a y b, total y por equipo), `RESULT_AT_MINUTE`
   (15/30/60/75), `LEADS_AT_ANY_TIME`, `COMEBACK_WIN`, `MATCH_FLOW` (Desarrollo del partido).
3. **Modelo**: λ por tramo de 15' por equipo a partir del reparto histórico de goles por tramos
   (ficha), escalado a la λ del partido. Lo dependiente del orden de los goles
   (`LEADS_AT_ANY_TIME`, `COMEBACK_WIN`) por simulación de procesos de Poisson por tramos.
4. **Liquidación** con los minutos de gol; si un gol no tiene minuto, NOT_SUPPORTED.
5. **Riesgo**: el reparto por tramos con 10 partidos por equipo es ruidoso. Se mezcla con el
   reparto de la liga (encogimiento) y se mide antes de darle peso.

### Fase 3 · Córners por mitad (grupo C) — HECHA 2026-12-06

Comprobación (una llamada, fixture 1557499): API-Football sí da `statistics_1h`/`statistics_2h`.
El usuario aprobó el presupuesto con reparto por equipo (≈20 llamadas por partido del lote + 10 para
liquidar, dentro de `hour-batch-prepare --confirm-external`). Implementada en
`bet_engine/markets/half_stats_markets.py`, `bet_engine/modeling/half_split.py` y
`bet_engine/ledger/half_stats.py`; tests en `test/test_half_stats.py`. "1.º córner" queda fuera.

Texto original del plan:

1. **Comprobar** con una única llamada (con `--confirm-external`) si API-Football devuelve
   estadísticas por mitad (`fixtures/statistics` con `half`) en las ligas que usamos, y desde
   qué temporada.
2. Si las hay: guardarlas en `api_fixture_stats` por mitad (coste: una llamada por partido de
   historial que falte; se presupuesta antes de lanzar nada) y crear `CORNERS_HALF_MOST`,
   `CORNERS_TOTAL_H1/H2`, `CORNERS_TEAM_H1/H2`, `CORNERS_TEAM_HALF_MOST` y rangos
   `CORNERS_RANGE`. Modelo: reparto de córners por mitad de cada equipo (su patrón "aprieta al
   principio o al final") contra el del rival, con encogimiento hacia la liga.
3. Si no las hay: estos mercados siguen fuera del motor. El analista puede citarlos en su lectura
   táctica, pero no se modelan ni se liquidan. "1.º córner" no se puede liquidar sin eventos de
   córner (API-Football no los da) y queda fuera en cualquier caso.

## 4. Qué cambia para el analista

Con la fase 1, la lista de preselección de cada partido incluiría estos mercados con su ancla y
los pp que pedirían para un PICK_LLM, igual que goles o córners. Por ejemplo, "Parte con más goles
→ 2ª parte" para un equipo que concede tarde. El encargo de cierre los trataría como cualquier
otra selección del catálogo.

## 5. Decisiones que necesito del usuario

1. Orden: empezar por la fase 1 (la que más mercados cubre con datos que ya tenemos).
2. Fase 3: autorizar la llamada de comprobación a API-Football (una sola, con `--confirm-external`).
