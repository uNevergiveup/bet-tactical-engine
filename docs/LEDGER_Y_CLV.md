# Ledger y CLV

El ledger (`bet_engine/ledger/store.py`, SQLite en `outputs/ledger/ledger.sqlite`) guarda **todas** las
selecciones analizadas de cada `cierre.json`, no solo las apostadas, para medir al modelo contra el mercado.
Una fila por `(fixture_id, selection_id)` con cuota y probabilidad justa de apertura y de última captura,
`p_model_raw`/`p_model_eff`, EV, carril, stake, decisión del LLM y resultado.

## Comandos (`tools/ledger_cli.py`)

```bash
.venv/bin/python tools/ledger_cli.py ingest-cierre --cierre-json RUTA/cierre.json [--db RUTA]
.venv/bin/python tools/ledger_cli.py ingest-settlement --liquidacion-json RUTA/liquidacion.json [--db RUTA]
.venv/bin/python tools/ledger_cli.py report [--db RUTA] [--min-n 30]
```

- `ingest-cierre` inserta o actualiza. Al actualizar **no** toca `odd_open*` ni `p_market_fair_open`.
- `ingest-settlement` escribe `result` (1 gana, 0 pierde, nulo si VOID/NOT_SUPPORTED) y, en la fila elegida,
  la decisión del LLM. Si la fila no existe cuenta `missing_in_ledger`.
- `report` imprime por `market_family` y total: Brier modelo y mercado, diferencia pareada, CLV y ROI plano.
  Con `n < min-n` los intervalos salen como `"n_insuficiente"`.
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

## Corrección de sesgo local en sombra

`p_shadow_local_bias` guarda la probabilidad con la corrección de `bet_engine/modeling/local_bias_shadow.py`
(solo over/under 2.5 y 1X2). **No entra en `p_model` ni en ninguna decisión.** El `report` añade
`shadow_vs_model_brier_diff_mean` e `ic_shadow_vs_model` (positivo = la sombra supera al modelo oficial).
Criterio de promoción: ≈300 selecciones liquidadas y el IC 95 % por encima de 0.
