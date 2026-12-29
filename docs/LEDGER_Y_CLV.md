# Ledger y CLV

El ledger ([`bet_engine/ledger/store.py`](file:///Users/antonio/Projects/bet-tactical-engine/bet_engine/ledger/store.py), SQLite en `outputs/ledger/ledger.sqlite`, esquema `1.6-ledger`) guarda las tablas de Capa 1 (`runs`, `fixtures`, `bwin_snapshots`, `bwin_quotes`, `lineups`, `lineup_players`, `research_reports`, `shortlist_candidates`, `observations`, `llm_decisions`), Capa 2 (`api_cache_index`, `api_fixture_stats`, `api_player_stats`) y las vistas `v_resultados_completos`, `v_partidos_resumen` y `v_api_cache_resumen`.

Guía paso a paso para consultar la base de datos: [BASE_DE_DATOS_SQLITE.md](file:///Users/antonio/Projects/bet-tactical-engine/docs/BASE_DE_DATOS_SQLITE.md).

## Comandos (`tools/ledger_cli.py`)

```bash
.venv/bin/python tools/ledger_cli.py ingest-all [--with-cache] [--db RUTA]
.venv/bin/python tools/ledger_cli.py ingest-cache [--db RUTA]
.venv/bin/python tools/ledger_cli.py ingest-run [--eval-dir RUTA] [--db RUTA]
.venv/bin/python tools/ledger_cli.py ingest-shortlist --lote-json RUTA/lote.json --shortlist RUTA/prefinalistas.json [--cierre-json RUTA] [--db RUTA]
.venv/bin/python tools/ledger_cli.py ingest-cierre --cierre-json RUTA/cierre.json [--db RUTA]
.venv/bin/python tools/ledger_cli.py ingest-settlement --liquidacion-json RUTA/liquidacion.json [--db RUTA]
.venv/bin/python tools/ledger_cli.py ingest-lote-observations --lote-json RUTA/lote.json [--db RUTA]
.venv/bin/python tools/ledger_cli.py settle-paper [--now-utc ISO] [--db RUTA]
.venv/bin/python tools/ledger_cli.py query [--view v_resultados_completos|v_partidos_resumen|v_api_cache_resumen] [--sql "SELECT ..."] [--limit 25] [--db RUTA]
.venv/bin/python tools/ledger_cli.py report [--db RUTA] [--min-n 30] [--tier A|B|C] [--since YYYY-MM-DD] [--only-settled]
```

- `ingest-cierre` inserta o actualiza. Al actualizar **no** toca `odd_open*` ni `p_market_fair_open`.
- `ingest-settlement` escribe `result` (1 gana, 0 pierde, nulo si VOID/NOT_SUPPORTED) y, en la fila elegida,
  la decisión del LLM. Si la fila no existe cuenta `missing_in_ledger`.
- `ingest-lote-observations` registra como fila "paper" (`source_stage = "prepare"`) **todas** las
  `priced_and_linked_options` de un lote (no solo las apostadas), con `tier` A/B/C y, si el lote trae
  `football_context.standings`, `plausibility_flag`. Nunca pisa una fila ya liquidada por el cierre
  (`source_stage = "cierre"`): solo completa columnas vacías. Lo invoca automáticamente
  `hour-batch-prepare` (hallazgos del Paso 2 de `docs/PLAN_CORRECCION_FLUJO.md`); ejecutarlo a mano
  sirve para reingestar un lote antiguo.
- `settle-paper` liquida contra el marcador final las filas "paper" pendientes (solo familias de la
  grilla de goles, igual límite que `ingest-settlement`). Lo invoca automáticamente
  `hour-batch-settle`. **Plazo (decisión del usuario, 2026-12-29; `bet_engine/ledger/settle_timing.py`)**:
  desde inicio + 1 h 50 min se pide el marcador y se liquida, siempre que API-Football dé el partido por
  terminado (FT/AET/PEN); si sigue en juego (descuento largo, prórroga, retraso) queda pendiente para la
  siguiente pasada. Entre 1 h 50 min y 2 h, un partido terminado sin estadísticas completas también espera;
  desde las 2 h se guarda con lo que haya.
- `report` imprime por `market_family` y total: Brier modelo y mercado, diferencia pareada, CLV y ROI plano.
  Con `n < min-n` los intervalos salen como `"n_insuficiente"`. Los filtros `--tier`/`--since`/
  `--only-settled` acotan las filas antes de agrupar. Añade `progreso_acreditacion` (n liquidadas por
  familia frente a `LIMITED_MIN_AGGREGATE_OOS_N` y por liga frente a `ACCREDITED_MIN_LEAGUE_OOS_N`,
  leídos de `calibration_accreditation.py`) y `llm` (ROI de "solo motor" frente a "motor + veto LLM"
  cuando hay `llm_decision`, `"INSUFICIENTE"` si n<30 por grupo).
- Copia de seguridad: `.venv/bin/python tools/backup_ledger.py --dest CARPETA`.

## Cómo leer las métricas

- `paired_brier_diff = (p_mercado - y)^2 - (p_modelo - y)^2`. **Positivo = el modelo es mejor que el
  mercado.** Solo es evidencia si el IC 95 % queda por encima de 0.
- `clv_fair = p_justa_última / p_justa_apertura - 1`. **Positivo = el mercado se movió a favor de lo tomado.**
- ROI plano: ponderado por stake, a cuota de apertura, solo filas apostadas y liquidadas.

## Limitaciones

- `odd_last` es la **última captura previa al kickoff**, no un cierre verdadero (no hay referencia sharp
  ni segundo origen de cuotas); el CLV es por tanto una aproximación.
- Tamaño de muestra orientativo: ≈80 selecciones para que el CLV diga algo; ≈1600 para el ROI.
  Son estimaciones, no umbrales formales.

- El Nivel B exploratorio (`exploratorios_paper.json`) y `plausibility_flag` son de **solo
  registro**: no autorizan nada ni cambian `stake_pct`. Sirven para medir después, no para decidir
  hoy.

## Corrección de sesgo local en sombra

`p_shadow_local_bias` guarda la probabilidad con la corrección de `bet_engine/modeling/local_bias_shadow.py`
(solo over/under 2.5 y 1X2). **No entra en `p_model` ni en ninguna decisión.** El `report` añade
`shadow_vs_model_brier_diff_mean` e `ic_shadow_vs_model` (positivo = la sombra supera al modelo oficial).
Criterio de promoción: ≈300 selecciones liquidadas y el IC 95 % por encima de 0.
